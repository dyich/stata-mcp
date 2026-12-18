"""Protocol tests run the installed CLI in a clean process."""

import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager

import pytest

pytestmark = pytest.mark.asyncio

TOOLS = {"stata_run_selection", "stata_run_file", "stata_session"}


class Client:
    def __init__(self, process):
        self.process = process
        self.seq = 0

    async def send(self, method, params=None, *, notification=False):
        request = {"jsonrpc": "2.0", "method": method}
        if not notification:
            self.seq += 1
            request["id"] = self.seq
        if params is not None:
            request["params"] = params
        self.process.stdin.write(json.dumps(request).encode() + b"\n")
        await self.process.stdin.drain()
        return self.seq

    async def read(self):
        line = await asyncio.wait_for(self.process.stdout.readline(), 30)
        assert line, "unexpected server exit"
        response = json.loads(line)
        assert "error" not in response, response
        return response

    async def rpc(self, method, params=None):
        seq = await self.send(method, params)
        result = await self.read()
        assert result["id"] == seq
        return result["result"]

    async def call(self, tool, *, error=False, **args):
        response = await self.rpc("tools/call", {"name": tool, "arguments": args})
        assert response.get("isError", False) == error, response
        return response["content"][0]["text"]


@asynccontextmanager
async def launch(*args, protocol="2025-11-25", console=True):
    command = ["stata-mcp"] if console else [sys.executable, "-I", "-m", "stata_mcp"]
    env = {k: v for k, v in os.environ.items() if k not in {"STATA_PATH", "STATA_EDITION"}}
    proc = await asyncio.create_subprocess_exec(
        *command, *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        env=env, limit=2**20,
    )
    client = Client(proc)
    try:
        if protocol:
            result = await client.rpc("initialize", {
                "protocolVersion": protocol,
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            })
            assert result["protocolVersion"] == protocol
            assert "tools" in result["capabilities"]
            await client.send("notifications/initialized", notification=True)
        yield client
    finally:
        if proc.returncode is None:
            proc.stdin.close()
            try:
                assert await asyncio.wait_for(proc.wait(), 12) == 0
            except TimeoutError:
                proc.kill()
                await proc.wait()
                raise


@pytest.mark.parametrize("protocol", ["2025-03-26", "2025-06-18", "2025-11-25"])
async def test_installed_command_without_stata(protocol):
    async with launch(protocol=protocol) as client:
        response = await client.rpc("tools/list")
        schema = {tool["name"]: tool["inputSchema"] for tool in response["tools"]}
        assert set(schema) == TOOLS
        assert schema["stata_run_file"]["required"] == ["file_path"]
        assert schema["stata_run_selection"]["required"] == ["selection"]
        assert await client.call("stata_session") == "{}"
        assert "STATA_PATH" in await client.call(
            "stata_run_selection", error=True, selection="display 42"
        )
        assert await client.call("stata_session") == "{}"


@pytest.mark.parametrize("first", ["tools/list", "server/discover"])
async def test_discovery_before_initialize(first):
    async with launch(protocol=None) as client:
        discovery = await client.rpc(first)
        if first == "server/discover":
            assert "2026-07-28" in discovery["supportedVersions"]
            discovery = await client.rpc("tools/list")
        assert {t["name"] for t in discovery["tools"]} == TOOLS


async def test_missing_installation(tmp_path):
    async with launch("--stata-path", str(tmp_path)) as client:
        message = await client.call("stata_run_selection", selection="display 42", error=True)
        assert "startup failed" in message
        assert await client.call("stata_session") == "{}"
