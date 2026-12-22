"""Protocol tests run the installed package with the selected Python."""

import asyncio
import base64
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from shutil import copytree

import psutil
import pytest

pytestmark = pytest.mark.asyncio

TOOLS = {"stata_run_selection", "stata_run_file", "stata_session", "stata_status"}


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
        text = response["content"][0]["text"]
        if len(response["content"]) > 1:
            assert "structuredContent" not in response
        elif tool != "stata_session" and (not error or "structuredContent" in response):
            assert response["structuredContent"]["output"] == text
        return text


@asynccontextmanager
async def launch(*args, protocol="2025-11-25", console=False, environment=None):
    command = ["stata-mcp"] if console else [sys.executable, "-P", "-m", "stata_mcp"]
    env = {k: v for k, v in os.environ.items() if k not in {"STATA_PATH", "STATA_EDITION"}}
    env.update(environment or {})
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
    async with launch(protocol=protocol, console=True) as client:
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


@pytest.fixture
def install(tmp_path):
    root = tmp_path / "模拟 Stata"
    package = root / "utilities" / "pystata"
    copytree(Path(__file__).parent / "fake", package)
    # Stata exposes sfi separately from its pystata package.
    (package / "sfi.py").rename(package.parent / "sfi.py")
    (package / "__init__.py").touch()
    return root


def simulation(root, *args, **options):
    return launch("--stata-path", str(root), "--edition", "se", *args, **options)


async def test_worker_shares_selected_python_and_packages(install):
    import jsonschema

    async with simulation(install) as client:
        paths = await client.call("stata_run_selection", selection="python")
        assert paths.splitlines() == [sys.executable, sys.prefix, jsonschema.__file__]


@pytest.mark.parametrize("backend", [None, "svg"])
async def test_imports_follow_do_file_and_children_get_standard_backend(
    install, tmp_path, monkeypatch, backend
):
    monkeypatch.delenv("MPLBACKEND", raising=False)
    if backend:
        monkeypatch.setenv("MPLBACKEND", backend)
    script = tmp_path / "job.do"
    script.write_text("local modules", encoding="utf-8")
    (tmp_path / "config.py").write_text("local_setting = 'local'", encoding="utf-8")
    (tmp_path / "stata.py").write_text("local_value = 'module'", encoding="utf-8")
    async with simulation(install) as client:
        result = await client.call("stata_run_file", file_path=str(script))
        assert result == f"local module {backend or 'Agg'}"


async def test_first_plot_reads_do_file_directory_settings(install, tmp_path, monkeypatch):
    monkeypatch.delenv("MPLBACKEND", raising=False)
    monkeypatch.delenv("MATPLOTLIBRC", raising=False)
    script = tmp_path / "draw.do"
    script.write_text("draw", encoding="utf-8")
    (tmp_path / "matplotlibrc").write_text("lines.linewidth: 7.25\n", encoding="utf-8")
    async with simulation(install) as client:
        assert await client.call("stata_run_selection", selection="matplotlib loaded") == "False"
        pytest.importorskip("matplotlib")
        result = await client.rpc("tools/call", {
            "name": "stata_run_file", "arguments": {"file_path": str(script)},
        })
        text, image = result["content"]
        assert text["text"] == "7.25 Agg"
        assert image["mimeType"] == "image/png"


async def wait_for_exit(pid):
    for _ in range(100):
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return
        except psutil.NoSuchProcess:
            return
        await asyncio.sleep(0.05)
    pytest.fail(f"Worker {pid} survived its parent")


async def busy_pid(root):
    for _ in range(200):
        if (root / "busy").exists():
            pid = (root / "busy").read_text(encoding="ascii")
            if pid:
                return int(pid)
        await asyncio.sleep(0.05)
    pytest.fail("The test command did not start")


async def test_lazy_sessions_and_normal_shutdown(install):
    async with simulation(install, "--max-sessions", "2") as c:
        await c.rpc("tools/list")
        assert await c.call("stata_session") == "{}"
        assert not (install / "started").exists()
        run = "stata_run_selection"
        assert await c.call(run, selection="store 甲", session_id="A") == "甲"
        assert await c.call(run, selection="get", session_id="B") == "empty"
        assert await c.call(run, selection="get", session_id="A") == "甲"
        assert (install / "started").read_text().splitlines() == ["se", "se"]
        assert "limit" in await c.call(run, selection="get", session_id="C", error=True)
        states = json.loads(await c.call("stata_session"))
        assert states == {"A": "ready", "B": "ready"}
        pid = int(await c.call(run, selection="pid", session_id="A"))
        await c.call("stata_session", action="destroy", session_id="A")
        await wait_for_exit(pid)
        assert await c.call(run, selection="get", session_id="A") == "empty"
        left = int(await c.call(run, selection="pid", session_id="A"))
        right = int(await c.call(run, selection="pid", session_id="B"))
        assert left != right
    await wait_for_exit(left)
    await wait_for_exit(right)


async def test_original_file_paths_and_long_selections(install, tmp_path):
    folder = tmp_path / "含有 空格"
    folder.mkdir()
    script = folder / "统计 结果.do"
    original = 'display "你好" ///\n    + "!"\nlog close _all\n'
    script.write_bytes(original.encode())
    async with simulation(install) as c:
        assert "existing .do" in await c.call(
            "stata_run_file", file_path="absent.do", error=True
        )
        assert not (install / "started").exists()
        output = await c.call("stata_run_file", file_path=str(script))
        assert output == "do " + original.strip()
        assert Path(await c.call("stata_run_selection", selection="cwd")) == folder
        path = await c.call("stata_run_selection", selection="cwd", working_dir=str(tmp_path))
        assert Path(path) == tmp_path
        assert await c.call(
            "stata_run_file", file_path=script.name, working_dir=str(folder)
        ) == output
        text = ("0123456789\n" * 20000) + "done"
        short = await c.call("stata_run_selection", selection=text)
        assert short.startswith("include 0123") and short.endswith("done")
        assert "[output shortened]" in short
        assert script.read_bytes() == original.encode()
        assert list(folder.iterdir()) == [script]


async def test_logs_and_error_recovery(install, tmp_path):
    logs = tmp_path / "日志 space"
    run = "stata_run_selection"
    async with simulation(install, "--log-dir", str(logs), "--max-chars", "256") as c:
        text = await c.call(run, selection="length")
        assert text.startswith("begin") and "[output shortened]" in text and "end\n" in text
        full = Path(text.split("Output file: ")[-1])
        assert full.parent == logs and full.read_text(encoding="utf-8").count("测") == 50000
        message = await c.call(run, error=True, selection="bad")
        assert "before error" in message and "r(111)" in message
        assert (await c.call(run, selection="get")).startswith("empty")
        assert len(list(logs.glob("*.log"))) == 3
        assert (install / "started").read_text().splitlines() == ["se"]


async def test_crash_does_not_replay(install):
    async with simulation(install) as c:
        run = "stata_run_selection"
        await c.call(run, selection="store keep", session_id="other")
        pid = int(await c.call(run, selection="pid"))
        assert "unexpectedly" in await c.call(run, selection="crash", error=True)
        await wait_for_exit(pid)
        assert json.loads(await c.call("stata_session")) == {"other": "ready"}
        assert await c.call(run, selection="get", session_id="other") == "keep"
        assert (install / "started").read_text().splitlines() == ["se", "se"]
        assert await c.call(run, selection="get") == "empty"


async def test_forced_shutdown_while_busy(install):
    async with simulation(install) as c:
        await c.send("tools/call", {
            "name": "stata_run_selection", "arguments": {"selection": "slow"},
        })
        pid = await busy_pid(install)
        c.process.kill()
        await asyncio.wait_for(c.process.wait(), 8)
        await wait_for_exit(pid)


async def test_invalid_tool_arguments_start_nothing(install):
    async with simulation(install) as client:
        for args in ({"selection": "get", "timeout": -1},
                     {"selection": "get", "timeout": 86401},
                     {"selection": "get", "session_id": "  "},
                     {"selection": "get", "session_id": "name\n"},
                     {"file_path": "other.do", "selection": "bad"},
                     {"session_id": "demo"}):
            await client.call("stata_run_selection", error=True, **args)
        folder = install / "price$"
        folder.mkdir()
        file = folder / "input.do"
        file.touch()
        for name, kwargs in (("stata_run_file", {"file_path": str(file)}),
                             ("stata_run_selection", {"selection": "get", "working_dir": str(folder)})):
            assert "macro" in await client.call(name, error=True, **kwargs)
        assert not (install / "started").exists()


async def test_environment_and_metadata(install, tmp_path):
    async with launch(environment={"STATA_PATH": "", "STATA_EDITION": ""}) as client:
        assert "Set --stata-path" in await client.call(
            "stata_run_selection", selection="get", error=True
        )
        await client.send("tools/list", {"cursor": "bogus"})
        response = json.loads(await asyncio.wait_for(client.process.stdout.readline(), 5))
        assert response["error"]["code"] == -32602
    env = {"STATA_PATH": str(install), "STATA_EDITION": " MP "}
    async with launch("--log-dir", str(tmp_path), environment=env) as client:
        result = await client.rpc("tools/call", {
            "name": "stata_run_selection",
            "arguments": {"selection": "length", "session_id": "研究 1"},
        })
        info = result["structuredContent"]
        assert info["output"] == result["content"][0]["text"]
        assert "[output shortened]" in info["output"]
        assert info["truncated"] and info["duration_ms"] >= 0
        assert info["session_id"] == "研究 1" and Path(info["output_file"]).is_file()
        assert (install / "started").read_text().strip() == "mp"


async def test_destroy_while_receiving(install):
    async with simulation(install) as c:
        run = "stata_run_selection"
        await c.call(run, selection="store kept", session_id="other")
        job = await c.send("tools/call", {"name": run, "arguments": {"selection": "slow"}})
        pid = await busy_pid(install)
        drop = await c.send("tools/call", {
            "name": "stata_session", "arguments": {"action": "destroy", "session_id": "default"},
        })
        ping = await c.send("ping")
        messages = [await c.read() for _ in range(3)]
        results = {message["id"]: message["result"] for message in messages}
        assert results[job]["isError"] and not results[drop].get("isError")
        assert ping in results
        await wait_for_exit(pid)
        assert await c.call(run, selection="get", session_id="other") == "kept"
        assert await c.call(run, selection="get") == "empty"


async def test_active_session_guard_and_cancellation(install):
    async with simulation(install) as c:
        run = "stata_run_selection"
        seq = await c.send("tools/call", {"name": run, "arguments": {"selection": "slow"}})
        pid = await busy_pid(install)
        assert "busy" in await c.call(run, selection="get", error=True)
        assert await c.call(run, selection="store kept", session_id="second") == "kept"
        # Pressing Esc, or a client's own timeout, must not cost the user their data.
        await c.send("notifications/cancelled", {"requestId": seq}, notification=True)
        assert "Still running" in await c.call("stata_status")
        assert psutil.pid_exists(pid)
        assert "still in memory" in await c.call(
            "stata_session", action="stop", session_id="default"
        )
        assert int(await c.call(run, selection="pid")) == pid
        assert await c.call(run, selection="get", session_id="second") == "kept"


async def test_long_run_reports_progress_and_keeps_its_result(install):
    async with simulation(install) as c:
        run = "stata_run_selection"
        await c.call(run, selection="store kept")
        assert "Nothing has run" not in await c.call("stata_status")
        text = await c.call(run, selection="brief", timeout=1)
        assert "not an error" in text and "first half" in text and "second" not in text
        assert json.loads(await c.call("stata_session")) == {"default": "busy"}
        # A second request must not start anything.
        assert "was not run" in await c.call(run, selection="store lost", error=True)
        for _ in range(2):  # Reading a result does not use it up.
            text = await c.call("stata_status", wait_seconds=20)
            assert text == "first half\nsecond half"
        assert await c.call(run, selection="get") == "kept"
        assert "Unknown session" in await c.call("stata_status", session_id="x", error=True)


async def test_unread_result_is_passed_on(install):
    async with simulation(install) as c:
        run = "stata_run_selection"
        assert "Still running" in await c.call(run, selection="brief", timeout=1)
        # Worker startup varies. Listing sessions leaves the first result unread.
        async with asyncio.timeout(20):
            while json.loads(await c.call("stata_session"))["default"] == "busy":
                await asyncio.sleep(0.1)
        text = await c.call(run, selection="store next")
        assert "earlier run finished" in text and "second half" in text
        assert text.endswith("[This run:]\nnext")
        assert await c.call(run, selection="get") == "next"


async def test_stop_keeps_the_session(install):
    async with simulation(install) as c:
        run = "stata_run_selection"
        await c.call(run, selection="store kept")
        assert "Nothing is running" in await c.call(
            "stata_session", action="stop", session_id="default"
        )
        await c.call(run, selection="slow", timeout=1)
        await c.call("stata_session", action="stop", session_id="default")
        result = await c.rpc("tools/call", {"name": "stata_status", "arguments": {}})
        assert not result.get("isError") and "--Break--" in result["content"][0]["text"]
        assert result["structuredContent"]["state"] == "stopped"
        assert await c.call(run, selection="get") == "kept"


async def test_fast_output_is_complete(install, tmp_path):
    logs = tmp_path / "logs"
    async with simulation(install, "--log-dir", str(logs), "--max-chars", "256") as c:
        text = await c.call("stata_run_selection", selection="flood")
        lines = Path(text.split("Output file: ")[-1]).read_text(encoding="utf-8").split("\n")
        assert lines[:2000] == [f"line {i}" for i in range(2000)]
        assert text.startswith("line 0\nline 1\n") and "line 1999\nend" in text


async def test_graphs_are_images_and_leave_no_files(install, tmp_path):
    async with simulation(install, environment={
        "TMP": str(tmp_path), "TEMP": str(tmp_path), "TMPDIR": str(tmp_path),
    }) as c:
        for names in (["Graph"], ["a", "b"]):
            result = await c.rpc("tools/call", {
                "name": "stata_run_selection",
                "arguments": {"selection": "graphs " + " ".join(names)},
            })
            # Claude Code ignores images beside structured content.
            assert "structuredContent" not in result
            text, *images = result["content"]
            assert text["text"] == "drawn"
            assert [base64.b64decode(i["data"]).decode() for i in images] == [
                "picture of " + name for name in names
            ]
            assert {i["mimeType"] for i in images} == {"image/png"}
        # The next run draws nothing and returns nothing.
        assert await c.call("stata_run_selection", selection="store x") == "x"
        many = " ".join(f"g{i}" for i in range(12))
        result = await c.rpc("tools/call", {
            "name": "stata_run_selection", "arguments": {"selection": "graphs " + many},
        })
        assert len(result["content"]) == 11 and "last 10 of 12" in result["content"][0]["text"]
        left = [path.name for path in tmp_path.glob("stata-mcp-*/*")]
        assert left == ["lock"]
    assert not list(tmp_path.glob("stata-mcp-*"))


async def test_disconnect_during_command(install):
    async with simulation(install) as c:
        await c.send("tools/call", {
            "name": "stata_run_selection", "arguments": {"selection": "slow"},
        })
        pid = await busy_pid(install)
    await wait_for_exit(pid)


@pytest.mark.skipif(not os.getenv("STATA_MCP_TEST_ROOT"), reason="Requires a local Stata license")
async def test_live_stata(tmp_path):
    """Explicit opt-in only. Use a new Stata process and synthetic data."""
    work = tmp_path / "测试 folder"
    work.mkdir()
    script = work / "分析.do"
    script.write_text(
        'assert _N == 3\nassert x == _n\n'
        'display "log-marker-" 6 * 7\n'
        'log close smoke\n'
        'generate y = x^2\nscatter y x\ngraph export "result.png"\n',
        encoding="utf-8",
    )
    async with launch("--stata-path", os.environ["STATA_MCP_TEST_ROOT"],
                      "--edition", os.getenv("STATA_EDITION", "mp")) as c:
        text = await c.call(
            "stata_run_selection", working_dir=str(work),
            selection='clear\nset obs 3\ngenerate x = _n\nlog using "session.log", text name(smoke)\ndisplay 6 * 7',
        )
        assert "42" in text
        # Streaming can lose individual prints, especially on repeated calls.
        for _ in range(3):
            executable = await c.call(
                "stata_run_selection", selection="python: import sys; print(sys.executable)"
            )
            assert sys.executable in executable
        await c.call("stata_run_file", file_path=str(script))
        assert "log-marker-42" in (work / "session.log").read_text(encoding="utf-8")
        assert (work / "result.png").read_bytes().startswith(b"\x89PNG")
        run = "stata_run_selection"
        assert "r(111)" in await c.call(run, selection="summarize absent_variable", error=True)

        async def pictures(code):
            result = await c.rpc("tools/call", {"name": run, "arguments": {"selection": code}})
            images = result["content"][1:]
            assert all(base64.b64decode(i["data"]).startswith(b"\x89PNG") for i in images)
            return len(images)

        assert await pictures("scatter y x, name(a)\nscatter x y, name(b)") == 2
        assert await pictures("scatter y x, nodraw") == 0
        # Returning a graph leaves r(), _rc and the current graph alone.
        assert await pictures(
            "global S_MCP_RC one\nglobal S_MCP_GRAPH two\nlocal stata_mcp three\n"
            "scatter x y, name(a, replace)\nsummarize x\ncapture nosuch"
        ) == 1
        assert "kept 2 199" in await c.call(run, selection='display "kept " r(mean) " " _rc')
        assert "macros one two three" in await c.call(
            run, selection='display "macros $S_MCP_RC $S_MCP_GRAPH `stata_mcp\'"'
        )
        assert "a stored in memory" in await c.call(run, selection="graph describe")
        text = await c.call(run, selection='browse x if x > 1\nbr\ndisplay "went on " r(min)')
        assert "2 rows selected" in text and "went on" in text

        loop = "import time\nfor _ in range(3000):\n    time.sleep(0.01)\n"
        script_py = tmp_path / "slow script.py"
        script_py.write_text(loop, encoding="utf-8")
        for code in (
            "forvalues i = 1/99 {\nsleep 300\n}",
            f"python:\n{loop}end",
            f'python script "{script_py.as_posix()}"',
        ):
            assert "Still running" in await c.call(run, selection=code, timeout=1)
            stopped = await c.call("stata_session", action="stop", session_id="default")
            assert "still in memory" in stopped
            assert "rows 3" in await c.call(run, selection='display "rows " _N')
        if os.name == "nt":
            # The command inside the program is hidden, uses a macro and
            # produces more text than a status preview. Bound the helper's life.
            helper = tmp_path / "blocked.py"
            helper.write_text(
                'import time\nprint("x" * 9000, flush=True)\ntime.sleep(15)\n',
                encoding="utf-8",
            )
            await c.call(run, selection=(
                "program define mcpwait\n"
                f'local helper "{helper.as_posix()}"\n'
                f'shell "{Path(sys.executable).as_posix()}" "`helper\'"\n'
                "end"
            ))
            assert "Still running" in await c.call(run, selection="mcpwait", timeout=1)
            async with asyncio.timeout(6):
                stopped = await c.call("stata_session", action="stop", session_id="default")
            assert "still in memory" in stopped
            await c.call(run, selection="assert _N == 3\nassert x == _n")
        # Far more than PyStata's own buffer holds.
        flood = "quietly forvalues i = 1/200000 {\nnoisily display `i'\n}\ndisplay \"last\""
        text = await c.call(run, selection=flood)
        assert "\n1\n2\n3\n" in text and "\n199999\n200000\n" in text
        cores = "python: from multiprocessing import current_process as p; print(p().daemon)"
        assert "False" in await c.call(run, selection=cores)
    assert sorted(path.name for path in work.iterdir()) == ["result.png", "session.log", "分析.do"]
