"""Code that runs only in the Stata worker process."""

import json
import multiprocessing
import os
import sys
import tempfile
import threading
from contextlib import suppress
from datetime import datetime
from multiprocessing.connection import wait
from pathlib import Path
from uuid import uuid4


def _watch_parent(parent):
    # The client may force-kill its MCP process while Stata is busy.
    wait([parent.sentinel])
    os._exit(0)


def _load(root, edition, scratch):
    for name in ("STATATMP", "TMP", "TEMP", "TMPDIR"):
        os.environ[name] = str(scratch)
    tempfile.tempdir = str(scratch)
    utilities = root / "utilities"
    if not (utilities / "pystata" / "config.py").is_file():
        raise FileNotFoundError(
            f"No PyStata found under {root}. Set --stata-path or STATA_PATH "
            "to the Stata installation directory containing utilities/pystata."
        )
    os.environ["SYSDIR_STATA"] = str(root)
    sys.path[:0] = [str(utilities), str(utilities / "pystata")]
    from pystata import config

    config.init(edition, splash=False)
    # PyStata's streaming thread temporarily swaps sys.stdout while polling.
    # That can drop Python prints. We return the captured result after execution.
    set_streaming = getattr(config, "set_streaming_output", None)
    if set_streaming is None:
        set_streaming = getattr(config, "set_streaming_output_mode", None)
    if set_streaming is not None:
        set_streaming("off")
    from pystata import stata

    return config, stata


def _quoted(path):
    # Reject names that could terminate the literal or trigger Stata macro expansion.
    value = path.as_posix()
    if any(ch in value for ch in ('"', "\r", "\n", "$", chr(96), "\\")):
        raise ValueError(f"Unsupported quote, newline, backslash or macro character in path: {path}")
    return f'"{value}"'


def _output(path, limit):
    # Bound reads even for very long regressions. Retain the final return code.
    if not path.is_file():
        return "", False
    with path.open("rb") as stream:
        body = stream.read(limit * 4).decode("utf-8", "replace").replace("\r\n", "\n")
        if not stream.read(1):
            if len(body) <= limit:
                return body, False
            tail = body
        else:
            stream.seek(-limit * 4, 2)
            tail = stream.read(limit * 4).decode("utf-8", "replace").replace("\r\n", "\n")
    half = limit // 2
    return body[:half] + "\n[output shortened]\n" + tail[-(limit - half):], True


def _execute(config, stata, job, scratch, logs, limit):
    key = uuid4().hex
    source = scratch / f"{key}.do"
    output = (logs / f"{datetime.now():%Y%m%d_%H%M%S_%f}_{key}.log"
              if logs else scratch / f"{key}.txt")
    error = ""
    try:
        # PyStata's output stream is independent of Stata's named log handles.
        config.set_output_file(str(output), replace=False)
        try:
            if job["cwd"]:
                stata.run("cd " + _quoted(Path(job["cwd"])), echo=False, inline=False)
            if "file" in job:
                command = "do " + _quoted(Path(job["file"]))
            else:
                # Include preserves the session's macro scope and supports long input.
                code = job["code"].replace("\r\n", "\n").replace("\r", "\n")
                source.write_text(code + "\n", encoding="utf-8", newline="\n")
                command = "include " + _quoted(source)
            stata.run(command, echo=False, inline=False)
        except Exception as exc:
            error = str(exc) or type(exc).__name__
        finally:
            config.close_output_file()
        text, truncated = _output(output, limit)
        text = text.strip()
        error = error.replace("\r\n", "\n")
        if error and error not in text:
            truncated |= len(error) > limit
            text = (text + "\n" + error[-limit:]).strip()
        details = {"truncated": truncated}
        if logs:
            text += f"\nOutput file: {output}"
            details["output_file"] = str(output)
        return {"text": text or "Stata completed.", "error": bool(error), "details": details}
    finally:
        # A transient Windows file lock must not turn success into a retry.
        # Session shutdown will also try to remove the entire scratch directory.
        for path in ([source] if logs else [source, output]):
            with suppress(OSError):
                path.unlink(missing_ok=True)


def worker(pipe, root, edition, scratch, logs, limit):
    parent = multiprocessing.parent_process()
    threading.Thread(target=_watch_parent, args=(parent,), daemon=True).start()
    # Keep native output, startup banners and user prints off the protocol channel.
    with open(os.devnull, "w") as sink:
        os.dup2(sink.fileno(), 1)
    with pipe:
        try:
            config, stata = _load(root, edition, scratch)
        except Exception as exc:
            failure = {"fatal": True, "error": True, "text": f"Stata startup failed: {exc}"}
            pipe.send_bytes(json.dumps(failure).encode())
            return
        pipe.send_bytes(b"{}")
        while True:
            try:
                raw = pipe.recv_bytes()
            except EOFError:
                return
            if not raw:
                return
            try:
                reply = _execute(config, stata, json.loads(raw), scratch, logs, limit)
            except Exception as exc:
                reply = {"error": True, "text": str(exc) or type(exc).__name__}
            pipe.send_bytes(json.dumps(reply, ensure_ascii=False).encode("utf-8"))
