"""Unit tests for output, pictures and clean-up."""

import asyncio
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from stata_mcp import engine, server, sessions
from stata_mcp.engine import ALREADY_READ, Engine, Output
from stata_mcp.sessions import Run, Session, Sessions, _lock, sweep


def fake(chunks=()):
    chunks = list(chunks)
    return SimpleNamespace(
        get_output=lambda: chunks.pop(0) if chunks else "",
        get_encode_str=str.encode,
        stlib=SimpleNamespace(StataSO_Execute=Mock(return_value=0)),
        chunks=chunks,
    )


def collect(chunks, limit):
    output = Output(fake(chunks), limit)
    while output.read():
        pass
    return output


def test_locked_scratch_files_do_not_hide_or_poison_results(tmp_path, monkeypatch):
    config = fake()
    paths = []

    def run(command, **kwargs):
        source = Path(command.split('"')[1])
        assert source.read_bytes() == b"display ///\n 42\n"
        paths.append(source)
        config.chunks.append("结果\r\n")

    def locked(*args, **kwargs):
        raise PermissionError("still open")

    monkeypatch.setattr(Path, "unlink", locked)
    engine = Engine(config, SimpleNamespace(run=run), tmp_path, None, 256)
    monkeypatch.setattr(engine, "images", lambda: ([], ""))
    for _ in range(2):
        result = engine.run({"code": "display ///\r\n 42", "cwd": None})
        assert result["text"] == "结果"
        assert not result["error"]
    assert len(set(paths)) == 2


@pytest.mark.parametrize("message,text", [
    (ALREADY_READ, "shown\nr(111);"),
    ("r(111);", "shown\nr(111);"),
    ("PyStata broke", "shown\nr(111);\nPyStata broke"),
])
def test_error_text_appears_once(tmp_path, monkeypatch, message, text):
    config = fake()

    def run(command, **kwargs):
        config.chunks.append("shown\nr(111);\n")
        raise SystemError(message)

    engine = Engine(config, SimpleNamespace(run=run), tmp_path, None, 256)
    monkeypatch.setattr(engine, "images", lambda: ([], ""))
    result = engine.run({"code": "x", "cwd": None})
    assert result["error"] and result["text"] == text


def test_normalize_before_counting_or_splitting():
    # A line ending may be split between two reads.
    assert collect(["a\r", "\nb\r\n"] * 64, 256).text() == ("a\nb\n" * 64, False)
    for n in (200, 5000):
        text, shortened = collect(["测\r\n" * n, "r(111)"], 257).text()
        assert shortened and "\r" not in text
        assert text.startswith("测\n" * 64) and text.endswith("r(111)")


def test_long_output_keeps_its_ends_and_little_memory():
    output = collect([f"line {i}\n" for i in range(20000)], 1000)
    assert len(output.head) + len(output.tail) <= 2000
    text, shortened = output.text()
    assert shortened and text.startswith("line 0\n") and text.endswith("line 19999\n")
    assert collect(["x" * 600, "y" * 400], 1000).text() == ("x" * 600 + "y" * 400, False)
    recent = collect([f"line {i}\n" for i in range(5000)], 40000).recent()
    assert recent.startswith("[earlier output omitted]\nline ") and len(recent) < 4100


@pytest.mark.parametrize("tail,waiting", [
    ('. display "name" _request(answer)\nname. ', True),
    ('\n. di _request(answer)\n. ', True),
    ('. pause message\npause: message\n-> . ', True),
    ('\n. di "Nearly done. "\nNearly done. ', False),
    ('\n. di _request(answer)\n. yes\n. sleep 5000\n. ', False),
    ('\n. di _request(answer)\n. yes\n', False),
])
def test_input_prompt_needs_more_than_a_period(tail, waiting):
    output = collect(["old\n" * 80, tail[:-1], tail[-1:]], 256)
    assert output.prompting() is waiting


def test_prompt_release_is_optional_and_only_after_stop(tmp_path):
    native = fake()
    worker = Engine(native, SimpleNamespace(), tmp_path, None, 256)
    native.chunks.append("pause: waiting\n-> . ")
    worker.output.read()
    assert not worker.release()  # Older Stata without the optional export.
    queue = native.stlib.StataSO_QueueInteractiveCommand = Mock()
    assert worker.output.prompting()
    queue.assert_not_called()
    assert worker.release()
    queue.assert_called_once_with(b"BREAK")


@pytest.mark.parametrize("label", ["", "Enter name: "])
def test_program_input_prompt_without_request_echo(label):
    output = collect(["log\n" * 2000, f". askname\n{label}. "], 20000)
    assert not output.prompting()
    output.last_write -= 1
    output.read()  # Polling an empty buffer does not reset the timer.
    assert output.prompting()
    output._add("answer\n")
    assert not output.prompting()


def test_python_shell_guard_is_scoped_to_current_run(tmp_path, monkeypatch):
    worker = Engine(fake(), SimpleNamespace(run=Mock()), tmp_path, None, 256)
    monkeypatch.setattr(worker, "images", lambda: ([], ""))
    worker.running = True
    worker.observe_spawn("subprocess.Popen", ("python.exe", "python task.py", None, None))
    assert not worker.python_shell
    worker.observe_spawn("subprocess.Popen", ("CMD.EXE", 'cmd /c "wait"', None, None))
    assert worker.python_shell
    kill = Mock()
    monkeypatch.setattr(engine, "_end_shell", kill)
    worker.release()
    kill.assert_not_called()
    worker.run({"code": "display 1", "cwd": None})
    assert not worker.python_shell


def test_stop_limits_shell_termination_to_one_matching_run(monkeypatch):
    import psutil

    def process(pid, cmd, started=20):
        child = Mock(pid=pid)
        child.name.return_value = "cmd.exe"
        child.create_time.return_value = started
        child.cmdline.return_value = ["cmd.exe", "/c", cmd]
        child.children.return_value = []
        return child

    previous = process(1, "wait", started=5)
    detached = process(2, "wait")
    other = process(3, "other")
    other.name.return_value = "python.exe"
    current = process(4, "wait")
    child = process(5, "child")
    current.children.return_value = [child]
    peer = process(6, "different")
    candidates = [previous, detached, other, current, peer]
    parent = Mock()
    parent.children.return_value = candidates
    monkeypatch.setattr(engine, "psutil", psutil, raising=False)
    monkeypatch.setattr(psutil, "Process", lambda: parent)
    monkeypatch.setattr(engine, "_launched", {detached.pid})
    assert not engine._end_shell(10)
    assert not any(proc.kill.called for proc in candidates)
    peer.name.side_effect = psutil.AccessDenied(peer.pid)
    assert not engine._end_shell(10)
    candidates.remove(peer)
    current.cmdline.return_value = ["cmd.exe", "/k", "wait"]
    assert not engine._end_shell(10)
    current.cmdline.return_value = ["cmd.exe", "/C", "set /p answer=expanded"]
    assert engine._end_shell(10)
    current.kill.assert_called_once()
    child.kill.assert_called_once()
    for proc in (previous, detached, other, peer):
        proc.kill.assert_not_called()


def test_winexec_uses_arguments_without_shell_and_preserves_documents(tmp_path, monkeypatch):
    macro = Mock()
    monkeypatch.setitem(sys.modules, "sfi", SimpleNamespace(Macro=macro))
    monkeypatch.setattr(engine.subprocess, "CREATE_NEW_CONSOLE", 16, raising=False)
    launch = Mock(return_value=SimpleNamespace(pid=42))
    monkeypatch.setattr(engine.subprocess, "Popen", launch)
    monkeypatch.setattr(engine, "_launched", set())
    startfile = Mock()
    monkeypatch.setattr(os, "startfile", startfile, raising=False)
    command = '"example app.exe" "测试 & 1"'
    macro.getLocal.return_value = command
    engine.launch()
    launch.assert_called_once_with(command, creationflags=16)
    assert engine._launched == {42}
    doc = tmp_path / "report 1.pdf"
    doc.touch()
    macro.getLocal.return_value = f'"{doc}"'
    failure = OSError()
    failure.winerror = 193
    launch.side_effect = failure
    engine.launch()
    startfile.assert_called_once_with(doc)
    macro.setLocal.assert_not_called()
    launch.side_effect = FileNotFoundError("missing")
    engine.launch()
    macro.setLocal.assert_called_once_with("problem", "missing")


def test_figures_are_captured_without_a_window(tmp_path, monkeypatch):
    matplotlib = pytest.importorskip("matplotlib")
    monkeypatch.chdir(tmp_path)
    previous = matplotlib.get_backend()
    matplotlib.use("module://stata_mcp.figures")
    import matplotlib.pyplot as plt

    from stata_mcp import figures

    try:
        for _ in range(2):
            plt.plot([1, 2])
            plt.show()
        assert not plt.get_fignums()
        plt.plot([2, 1])  # Not shown, as at the end of a notebook cell.
        images, problems = figures.take()
        assert len(images) == 3 and not problems
        assert all(image.startswith(b"\x89PNG") for image in images)
        plt.title("$\\broken{$")
        images, problems = figures.take()
        assert not images and "not attached" in problems[0]
        assert figures.take() == ([], [])
        assert not list(tmp_path.iterdir())
    finally:
        matplotlib.use(previous)


def test_sweep_does_not_lock_a_session_during_creation(tmp_path, monkeypatch):
    scratch = tmp_path / "stata-mcp-starting"
    scratch.mkdir()
    claim = Mock()
    monkeypatch.setattr(sessions, "_claim", claim)
    # Reproduce the interval between opening the marker and obtaining its lock.
    with (scratch / "lock").open("xb"):
        sweep(tmp_path)
        claim.assert_not_called()
        assert scratch.exists()


def test_sweep_removes_only_abandoned_folders(tmp_path):
    for name in ("stata-mcp-dead", "stata-mcp-live", "stata-mcp-unknown", "stata-mcp-repo", "other"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "big.tmp").write_bytes(b"x")
    _lock(tmp_path / "other" / "lock").close()
    unrelated = tmp_path / "stata-mcp-repo" / "lock"
    unrelated.write_bytes(b"another program")
    _lock(tmp_path / "stata-mcp-dead" / "lock").close()
    with _lock(tmp_path / "stata-mcp-live" / "lock"):
        sweep(tmp_path)
        assert {path.name for path in tmp_path.iterdir()} == {
            "stata-mcp-live", "stata-mcp-unknown", "stata-mcp-repo", "other"
        }
        assert unrelated.read_bytes() == b"another program"
        assert (tmp_path / "stata-mcp-live" / "big.tmp").exists()
    sweep(tmp_path)
    assert not (tmp_path / "stata-mcp-live").exists()


def test_never_work_in_the_windows_folder(tmp_path, monkeypatch):
    system = tmp_path / "Windows" / "system32"
    system.mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("SystemRoot", str(tmp_path / "Windows"))
    monkeypatch.setattr(Path, "home", lambda: home)
    for documents in (False, True):
        if documents:
            (home / "Documents").mkdir()
        monkeypatch.chdir(system)
        server.leave_system_folder()
        assert Path.cwd() == (home / "Documents" if documents else home)
    monkeypatch.chdir(tmp_path)
    server.leave_system_folder()
    assert Path.cwd() == tmp_path
    monkeypatch.delenv("SystemRoot")
    server.leave_system_folder()


@pytest.mark.parametrize("filename,interrupt", [
    ("<stdin>", True),
    ("<string>", True),
    ("pystata_jobs/slow.py", True),
    ("pystata/core/stout.py", False),
])
def test_stop_checks_only_frames_above_engine_run(tmp_path, monkeypatch, filename, interrupt):
    config = fake()
    config.stlib.StataSO_SetBreak = Mock()
    stata = SimpleNamespace(__file__=str(tmp_path / "pystata" / "stata.py"))
    engine = Engine(config, stata, tmp_path, None, 256)
    engine.running = True

    def frame(path, back=None):
        return SimpleNamespace(f_code=SimpleNamespace(co_filename=str(path)), f_back=back)

    # The worker itself can be launched from <string>. Ignore that outer frame.
    run = SimpleNamespace(f_code=Engine.run.__code__, f_back=frame("<string>"))
    caller = frame(filename if filename.startswith("<") else tmp_path / filename, run)
    top = frame(Engine.stop.__code__.co_filename, caller)
    monkeypatch.setattr("sys._current_frames", lambda: {engine.thread: top})
    inject = Mock()
    monkeypatch.setattr("ctypes.pythonapi.PyThreadState_SetAsyncExc", inject)
    engine.stop()
    assert inject.called == interrupt
    assert config.stlib.StataSO_SetBreak.called != interrupt


@pytest.mark.asyncio
async def test_stop_during_startup_skips_the_command():
    sessions = Sessions(None)
    session = Session.__new__(Session)
    session.pipe = Mock()
    session.ready = asyncio.get_running_loop().create_future()
    session.run = Run(session.ask("run", job={"code": "slow"}))
    asyncio.get_running_loop().call_soon(session.ready.set_result, {})
    assert "Stopped before execution" in await sessions.stop("A", session)
    session.pipe.send_bytes.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [True, False])
async def test_stop_does_not_hide_a_concurrent_result(error):
    sessions = Sessions(None)
    result = asyncio.get_running_loop().create_future()

    async def stop(action):
        assert action == "stop"
        result.set_result({"error": error, "text": "r(111);" if error else "done"})
        await asyncio.sleep(0)
        session.run = None  # The session may have moved on by now.

    async def work():
        return await result

    session = SimpleNamespace(ask=stop, ready=Mock(), run=Run(work()))
    if error:
        with pytest.raises(ValueError, match=r"r\(111\)"):
            await sessions.stop("A", session)
    else:
        assert "finished" in await sessions.stop("A", session)


@pytest.mark.asyncio
async def test_close_yields_and_waits_for_reader_before_closing_pipe():
    session = Session.__new__(Session)
    session.process = Mock()
    session.process.is_alive.side_effect = [True, True, True, False]
    session.pipe, session.temp, session.lock, session.reader = Mock(), Mock(), Mock(), Mock()
    loop = asyncio.get_running_loop()
    session.ready = loop.create_future()
    session.ready.set_result({})
    release = loop.create_future()
    session.run = SimpleNamespace(active=True, task=release)
    stopped = asyncio.Event()
    main = threading.get_ident()

    def join(timeout):
        assert threading.get_ident() != main
        assert 0 < timeout <= 5

    session.process.join.side_effect = join
    session.reader.join.side_effect = join
    session.process.close.side_effect = lambda: loop.call_soon_threadsafe(stopped.set)
    closing = asyncio.create_task(session.close())
    await asyncio.wait_for(stopped.wait(), 3)
    session.reader.join.assert_called_once()
    session.pipe.close.assert_not_called()
    session.temp.cleanup.assert_not_called()
    release.set_exception(EOFError())
    await asyncio.wait_for(closing, 3)
    session.pipe.close.assert_called_once()
    session.temp.cleanup.assert_called_once()
    session.process.kill.assert_called_once()


def test_substitute_commands_ship_with_the_package():
    folder = Path(server.__file__).parent / "ado"
    for path in folder.glob("*.ado"):
        assert f"program define {path.stem}" in path.read_text(encoding="utf-8")
    assert {"browse", "br", "edit", "winexec"} <= {path.stem for path in folder.glob("*.ado")}
    assert os.listdir(folder)
