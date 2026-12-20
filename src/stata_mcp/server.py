"""stdio entry point. Tool discovery does not start or import Stata."""

import argparse
import asyncio
import os
import sys
from importlib.metadata import version
from pathlib import Path

import mcp_types as types
from anyio.abc import ObjectReceiveStream
from jsonschema import Draft202012Validator
from mcp import MCPError, stdio_server
from mcp.server.lowlevel.server import Server

from .sessions import Sessions

SESSION = {"type": "string", "minLength": 1, "maxLength": 128}
RUN = {
    "session_id": {**SESSION, "description": "Reuse this session's data. Defaults to default."},
    "timeout": {"type": "integer", "minimum": 1, "default": 600,
                "description": "Seconds including startup. A timeout discards this session."},
    "working_dir": {"type": "string", "minLength": 1,
                    "description": "Existing directory for Stata. Prefer an absolute path."},
}


def tool(name, description, properties, required=()):
    return types.Tool(
        name=name,
        description=description,
        input_schema={
            "type": "object", "properties": properties,
            "required": list(required), "additionalProperties": False,
        },
    )


TOOLS = {
    spec.name: spec for spec in (
        tool(
            "stata_run_selection",
            "Execute trusted Stata code in a persistent local session. "
            "Use graph export to save a graph. Omit working_dir to keep Stata's current folder.",
            {"selection": {"type": "string", "minLength": 1}, **RUN},
            ["selection"],
        ),
        tool(
            "stata_run_file",
            "Run an existing .do file unchanged. Defaults to its parent directory. "
            "Resolve a relative file_path against working_dir or the server launch directory.",
            {"file_path": {"type": "string", "minLength": 1}, **RUN},
            ["file_path"],
        ),
        tool(
            "stata_session",
            "List this client's sessions or destroy one by session_id. "
            "Destroy stops any active command and discards unsaved state.",
            {"action": {"type": "string", "enum": ["list", "destroy"], "default": "list"},
             "session_id": SESSION},
        ),
    )
}


# Discovery handling adapted from dyich/colab-mcp-plus, copyright 2026 Google Inc.
# Modified for Stata MCP to supply defaults only for versionless discovery.
# Licensed under Apache-2.0. See notices/colab-mcp-plus.txt.
class Requests(ObjectReceiveStream):
    """Accommodate clients whose first message is discovery without a version."""

    def __init__(self, stream):
        self.stream = stream
        self.discovery = None

    async def receive(self):
        item = await self.stream.receive()
        request = getattr(item, "message", None)
        if isinstance(request, types.JSONRPCRequest):
            params = request.params or {}
            meta = params.get("_meta", {})
            if isinstance(meta, dict):
                if self.discovery is None:
                    self.discovery = (
                        request.method in {"server/discover", "tools/list"}
                        and types.PROTOCOL_VERSION_META_KEY not in meta
                    )
                if self.discovery:
                    meta.setdefault(types.PROTOCOL_VERSION_META_KEY, "2026-07-28")
                    meta.setdefault(types.CLIENT_CAPABILITIES_META_KEY, {})
                    request.params = {**params, "_meta": meta}
        return item

    async def aclose(self):
        await self.stream.aclose()


async def serve(options):
    sessions = Sessions(options)

    async def list_tools(ctx, params):
        return types.ListToolsResult(tools=list(TOOLS.values()))

    async def call_tool(ctx, params):
        if params.name not in TOOLS:
            raise MCPError(code=types.INVALID_PARAMS, message="Unknown tool")
        args = params.arguments or {}
        schema = TOOLS[params.name].input_schema
        problem = next(Draft202012Validator(schema).iter_errors(args), None)
        if problem:
            key = next(iter(problem.path), "arguments")
            return types.CallToolResult(
                content=[types.TextContent(text=f"Invalid {key}. Check the {params.name} tool schema.")],
                is_error=True,
            )
        try:
            if params.name == "stata_session":
                text, failed = sessions.manage(args), False
            else:
                result = await sessions.run(args)
                text, failed = result["text"], result["error"]
        except (OSError, ValueError) as exc:
            text, failed = str(exc), True
        return types.CallToolResult(content=[types.TextContent(text=text)], is_error=failed)

    server = Server(
        "stata-mcp", version=version("stata-mcp"),
        instructions="Only run trusted Stata code. Reuse session_id for related requests. "
                     "A client restart loses the session. Never silently retry a failed do-file.",
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        get_tool_input_schema=lambda key: TOOLS[key].input_schema if key in TOOLS else None,
    )
    try:
        async with stdio_server() as (reader, writer):
            await server.run(Requests(reader), writer, server.create_initialization_options())
    finally:
        sessions.close()


def main():
    parser = argparse.ArgumentParser(description="Serve local Stata sessions over MCP stdio.")
    parser.add_argument(
        "--version", action="version",
        version=f"stata-mcp {version('stata-mcp')} (Python {sys.version.split()[0]} at {sys.executable})",
    )
    parser.add_argument("--stata-path", type=Path, default=os.getenv("STATA_PATH"),
                        help="Stata installation directory containing utilities/pystata")
    parser.add_argument("--edition", choices=["mp", "se", "be"],
                        default=os.getenv("STATA_EDITION", "mp"))
    parser.add_argument("--max-sessions", type=int, default=4, help="Maximum workers per client")
    parser.add_argument("--max-chars", type=int, default=40000, help="Output preview length")
    parser.add_argument("--log-dir", type=Path, help="Optional folder for full UTF-8 text logs")
    options = parser.parse_args()
    if options.max_sessions < 1 or options.max_chars < 256:
        parser.error("--max-sessions must be positive and --max-chars must be at least 256")
    if options.stata_path:
        options.stata_path = options.stata_path.expanduser().resolve()
    if options.log_dir:
        options.log_dir = options.log_dir.expanduser().resolve()
        options.log_dir.mkdir(parents=True, exist_ok=True)
    asyncio.run(serve(options))
