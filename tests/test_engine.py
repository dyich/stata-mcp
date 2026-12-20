"""Regression tests for output capture and session cleanup."""

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from stata_mcp.engine import _execute, _output
from stata_mcp.sessions import Session


def test_locked_scratch_files_do_not_hide_or_poison_results(tmp_path, monkeypatch):
    paths = []

    def capture(path, replace):
        assert not replace
        output = Path(path)
        assert not output.exists()
        output.write_bytes("结果\r\n".encode())
        paths.append(output)

    def run(command, **kwargs):
        source = Path(command.split('"')[1])
        assert source.read_bytes() == b"display ///\n 42\n"
        paths.append(source)

    def locked(*args, **kwargs):
        raise PermissionError("still open")

    monkeypatch.setattr(Path, "unlink", locked)
    config = SimpleNamespace(set_output_file=capture, close_output_file=Mock())
    stata = SimpleNamespace(run=run)
    job = {"code": "display ///\r\n 42", "cwd": None}
    for _ in range(2):
        result = _execute(config, stata, job, tmp_path, None, 256)
        assert result["text"] == "结果"
        assert not result["error"]
    assert len(set(paths)) == 4


def test_normalize_before_counting_or_splitting(tmp_path):
    path = tmp_path / "out"
    path.write_bytes(b"a\r\n" * 128)
    assert _output(path, 256) == ("a\n" * 128, False)
    for n in (200, 5000):
        path.write_bytes(("测\r\n" * n + "r(111)").encode())
        text, shortened = _output(path, 257)
        assert shortened and "\r" not in text and "�" not in text
        assert text.startswith("测\n" * 64) and text.endswith("r(111)")


@pytest.mark.asyncio
async def test_close_yields_and_waits_for_receiver_before_closing_pipe():
    session = Session.__new__(Session)
    session.process = Mock()
    session.process.is_alive.side_effect = [True, True, True, False]
    session.pipe = Mock()
    session.temp = Mock()
    session.pending = asyncio.get_running_loop().create_future()
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    main = threading.get_ident()

    def join(timeout):
        assert threading.get_ident() != main
        assert 0 < timeout <= 1

    session.process.join.side_effect = join
    session.process.close.side_effect = lambda: loop.call_soon_threadsafe(stopped.set)
    closing = asyncio.create_task(session.close())
    await asyncio.wait_for(stopped.wait(), 3)
    session.pipe.close.assert_not_called()
    session.temp.cleanup.assert_not_called()
    session.pending.set_exception(EOFError())
    await asyncio.wait_for(closing, 3)
    session.pipe.close.assert_called_once()
    session.temp.cleanup.assert_called_once()
    session.process.kill.assert_called_once()
