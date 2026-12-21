"""Code that runs only in the Stata worker process."""

import base64
import ctypes
import json
import multiprocessing
import os
import queue
import shutil
import sys
import tempfile
import threading
from contextlib import suppress
from datetime import datetime
from multiprocessing.connection import wait
from pathlib import Path
from uuid import uuid4

MAX_IMAGES = 10
IMAGE_WIDTH = 1000
RECENT_CHARS = 4000
POLL_SECONDS = 0.05
# PyStata raises this when the error text has already been read from its buffer.
ALREADY_READ = "failed to execute the specified command"


def _watch_parent(parent, scratch):
    # The client may force-kill its MCP process while Stata is busy.
    wait([parent.sentinel])
    # Stata still holds a few tiny files open. Leave the lock file, so that the next
    # server recognizes the folder and removes the rest.
    for path in scratch.iterdir():
        if path.name != "lock":
            shutil.rmtree(path, ignore_errors=True)
            with suppress(OSError):
                path.unlink(missing_ok=True)
    os._exit(0)


def _load(root, edition, scratch):
    for name in ("STATATMP", "TMP", "TEMP", "TMPDIR"):
        os.environ[name] = str(scratch)
    tempfile.tempdir = str(scratch)
    # plt.show() returns the figure to the client. No window and no file.
    os.environ.setdefault("MPLBACKEND", "module://stata_mcp.figures")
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
    # That can drop Python prints. Output reads the same buffer without the swap.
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


class Output:
    """Stata's output in order, held in memory and readable while a command runs.

    PyStata keeps only about the last 1.6 million characters, so read it often.
    """

    def __init__(self, config, limit):
        self.limit = limit
        self.lock = threading.RLock()
        self.log = None
        self.start()
        self._read = config.get_output
        # PyStata calls this name for its own final read, so both stay in order.
        config.get_output = self.read
        config.stoutputf = self

    def start(self, log=None):
        with self.lock:
            self.head, self.tail, self.size, self.carry = "", "", 0, ""
            self.log = log

    def write(self, text):
        """PyStata prints what it read. It is already stored."""

    flush = close = lambda self: None

    def read(self):
        with self.lock:
            text = self._read()
            self._add(text)
            return text

    def discard(self):
        with self.lock:
            while self._read():
                pass

    def _add(self, text):
        # A line ending may arrive in two parts.
        text = (self.carry + text).replace("\r\n", "\n")
        self.carry = "\r" if text.endswith("\r") else ""
        text = text.removesuffix("\r")
        if self.log:
            self.log.write(text)
        self.size += len(text)
        room = self.limit - len(self.head)
        self.head += text[:room]
        self.tail = (self.tail + text[room:])[-self.limit:] if text[room:] else self.tail

    def text(self):
        """Bounded even for very long regressions. Retain the final return code."""
        with self.lock:
            if self.size <= self.limit:
                return self.head, False
            half = self.limit // 2
            end = (self.head + self.tail)[-(self.limit - half):]
            return self.head[:half] + "\n[output shortened]\n" + end, True

    def recent(self):
        # Status may arrive during graph export or after the log has closed.
        # Only PyStata and the follower read the native buffer.
        with self.lock:
            text = self.head + self.tail
            if len(text) <= RECENT_CHARS:
                return text
            tail = text[-RECENT_CHARS:]
            return "[earlier output omitted]\n" + (tail.partition("\n")[2] or tail)


class Engine:
    def __init__(self, config, stata, scratch, logs, limit):
        self.config, self.stata, self.scratch, self.logs = config, stata, scratch, logs
        self.output = Output(config, limit)
        self.thread = threading.get_ident()
        self.running = False
        # Last in the search path, so a real command of the same name wins.
        self.quietly(f"adopath + {_quoted(Path(__file__).parent / 'ado')}")
        self.output.discard()

    def quietly(self, command):
        return self.config.stlib.StataSO_Execute(self.config.get_encode_str(command), False)

    def run(self, job):
        source = self.scratch / f"{uuid4().hex}.do"
        log = None
        if self.logs:
            name = f"{datetime.now():%Y%m%d_%H%M%S_%f}_{source.stem}.log"
            log = (self.logs / name).open("x", encoding="utf-8", newline="\n")
        self.output.start(log)
        self.quietly("quietly _gr_list on")  # Notes graphs drawn from here on.
        done = threading.Event()

        def follow():
            while not done.wait(POLL_SECONDS):
                self.output.read()

        follower = threading.Thread(target=follow, daemon=True)
        follower.start()
        error = ""
        try:
            if job["cwd"]:
                self.stata.run("cd " + _quoted(Path(job["cwd"])), echo=False, inline=False)
            if "file" in job:
                command = "do " + _quoted(Path(job["file"]))
            else:
                # Include preserves the session's macro scope and supports long input.
                code = job["code"].replace("\r\n", "\n").replace("\r", "\n")
                source.write_text(code + "\n", encoding="utf-8", newline="\n")
                command = "include " + _quoted(source)
            self.running = True
            self.stata.run(command, echo=False, inline=False)
        except (Exception, KeyboardInterrupt) as exc:
            error = str(exc) or type(exc).__name__
        finally:
            self.running = False
            done.set()
            follower.join()
            # A transient Windows file lock must not turn success into a retry.
            # The scratch directory is removed when the session ends.
            with suppress(OSError):
                source.unlink(missing_ok=True)
        self.output.read()
        text, truncated = self.output.text()
        text, error = text.strip(), error.replace("\r\n", "\n").strip()
        if error and error != ALREADY_READ and error not in text:
            text = (text + "\n" + error[-self.output.limit:]).strip()
        images, note = self.images()
        details = {"truncated": truncated}
        if log:
            log.close()
            text += f"\nOutput file: {log.name}"
            details["output_file"] = log.name
        return {
            "text": "\n".join(filter(None, (text, note))) or "Stata completed.",
            "error": bool(error), "details": details, "images": images,
        }

    def images(self):
        """Pictures made by the last run, newest last. Nothing is left on disk."""
        images, notes, total = [], [], 0
        figures = sys.modules.get("stata_mcp.figures")
        if figures:
            images, problems = figures.take()
            notes += problems
            total = len(images)
        try:
            names = self.graph_names()
            if names:
                total += len(names)
                images = self.graphs(names, notes) + images
        except Exception as exc:  # Never lose a result over its picture.
            notes.append(f"[graphs not attached: {exc}]")
        finally:
            self.output.discard()
        if total > MAX_IMAGES:
            notes.append(f"[only the last {MAX_IMAGES} of {total} images are attached]")
        encoded = [base64.b64encode(image).decode("ascii") for image in images[-MAX_IMAGES:]]
        return encoded, "\n".join(notes)

    def graph_names(self):
        from sfi import Macro

        # The user's r() results must survive for the next call.
        token = "mcp" + uuid4().hex[:16]
        if self.quietly(f"_return hold {token}"):
            raise RuntimeError("could not preserve Stata results")
        try:
            if self.quietly("quietly _gr_list list"):
                return []
            return Macro.getGlobal("r(_grlist)").split()
        finally:
            self.quietly(f"_return restore {token}")

    def graphs(self, names, notes):
        from sfi import Macro

        images = []
        # Use a private local. Fixed macro names overwrite the caller's state.
        token = "mcp" + uuid4().hex[:16]
        code, current, held = "", "", False
        try:
            self.quietly(f"local {token} = _rc")
            code = Macro.getLocal(token)
            held = self.quietly(f"_return hold {token}") == 0
            if not held:
                raise RuntimeError("could not preserve Stata results")
            if not self.quietly(f"gr_current {token} : , query"):
                current = Macro.getLocal(token)
            for name in names[-MAX_IMAGES:]:
                target = self.scratch / f"{uuid4().hex}.png"
                try:
                    # Export finds an unnamed graph only after displaying it.
                    self.quietly(f"quietly graph display {name}")
                    rc = self.quietly(
                        f"quietly graph export {_quoted(target)}, name({name}) "
                        f"width({IMAGE_WIDTH}) replace"
                    )
                    if rc:
                        notes.append(f"[graph {name} not attached: export returned {rc}]")
                    else:
                        images.append(target.read_bytes())
                except OSError as exc:
                    notes.append(f"[graph {name} not attached: {exc}]")
                finally:
                    with suppress(OSError):
                        target.unlink(missing_ok=True)
        finally:
            if current:
                self.quietly(f"quietly graph display {current}")
            self.quietly(f"macro drop _{token}")
            if held:
                self.quietly(f"_return restore {token}")
            self.quietly(f"capture error {code or 0}")
        return images

    def stop(self):
        """Interrupt the command and keep the data. Called from another thread."""
        if not self.running:
            return
        # Inline Python uses <stdin> or <string>, but python script has a real
        # filename. Exclude PyStata and our own output handling in either case.
        pystata = Path(self.stata.__file__).parent
        package = Path(__file__).parent
        frame = sys._current_frames().get(self.thread)
        user_code = False
        while frame and frame.f_code is not Engine.run.__code__:
            filename = Path(os.path.normpath(frame.f_code.co_filename))
            if not filename.is_relative_to(pystata) and not filename.is_relative_to(package):
                user_code = True
            frame = frame.f_back
        # The process launcher below Engine.run may itself have a <string> frame.
        if frame and user_code:
            ctypes.pythonapi.PyThreadState_SetAsyncExc(
                ctypes.c_ulong(self.thread), ctypes.py_object(KeyboardInterrupt)
            )
        else:
            self.config.stlib.StataSO_SetBreak()


def worker(pipe, root, edition, scratch, logs, limit):
    parent = multiprocessing.parent_process()
    threading.Thread(target=_watch_parent, args=(parent, scratch), daemon=True).start()
    # A daemon process may not start others, which limits joblib and scikit-learn to
    # one core. The server still ends this process, and _watch_parent backs it up.
    multiprocessing.current_process()._config["daemon"] = False
    # Keep native output, startup banners and user prints off the protocol channel.
    with open(os.devnull, "w") as sink:
        os.dup2(sink.fileno(), 1)
    sending = threading.Lock()

    def send(message):
        with sending:
            pipe.send_bytes(json.dumps(message, ensure_ascii=False).encode("utf-8"))

    try:
        engine = Engine(*_load(root, edition, scratch), scratch, logs, limit)
    except Exception as exc:
        send({"fatal": True, "error": True, "text": f"Stata startup failed: {exc}"})
        return
    send({})
    jobs = queue.SimpleQueue()

    def control():
        """Answer while Stata is busy. Runs go to the main thread."""
        while True:
            try:
                raw = pipe.recv_bytes()
            except (EOFError, OSError):
                raw = b""
            if not raw:
                jobs.put(None)
                return
            message = json.loads(raw)
            if message["do"] == "run":
                jobs.put(message)
                continue
            try:
                if message["do"] == "stop":
                    engine.stop()
                reply = {"text": engine.output.recent()}
            except Exception as exc:
                reply = {"text": f"{type(exc).__name__}: {exc}"}
            send({"id": message["id"], **reply})

    threading.Thread(target=control, daemon=True).start()
    while (message := jobs.get()) is not None:
        try:
            reply = engine.run(message["job"])
        except (Exception, KeyboardInterrupt) as exc:
            reply = {"error": True, "text": str(exc) or type(exc).__name__}
        send({"id": message["id"], **reply})
