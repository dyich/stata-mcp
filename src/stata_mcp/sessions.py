"""One isolated process per active Stata session."""

import asyncio
import json
import multiprocessing
import os
import shutil
import stat
import tempfile
import threading
from contextlib import suppress
from itertools import count
from pathlib import Path
from time import monotonic

from .engine import _quoted, worker

SPAWN = multiprocessing.get_context("spawn")
PREFIX = "stata-mcp-"
MARKER = b"stata-mcp session scratch v1\n"
# Clients stop waiting on their own. Codex does so after 60 seconds by default.
RUN_WAIT = 50
STOP_WAIT = 10
TAIL_CHARS = 2000
FOLLOW = "Follow it with stata_status. Do not run the code again."
PROMPTING = (
    "Stata seems to be waiting for typed input, for example at pause or _request(). "
    "Nobody can type here. Stop the command with stata_session and remove that line."
)


def command(args):
    folder = args.get("working_dir")
    cwd = Path(folder).expanduser().resolve() if folder else None
    if cwd and not cwd.is_dir():
        raise NotADirectoryError(f"Working directory does not exist: {cwd}")
    if cwd:
        _quoted(cwd)
    if "file_path" in args:
        path = ((cwd or Path.cwd()) / Path(args["file_path"]).expanduser()).resolve()
        if not path.is_file() or path.suffix.lower() != ".do":
            raise ValueError(f"Expected an existing .do file: {path}")
        _quoted(path)
        return {"file": str(path), "cwd": str(cwd or path.parent)}
    return {"code": args["selection"], "cwd": str(cwd) if cwd else None}


def _lock(path):
    """Mark a scratch folder as in use until this process ends, however it ends."""
    file = path.open("xb")
    try:
        _claim(file)
        file.write(MARKER)
        file.flush()
    except BaseException:
        file.close()
        raise
    return file


def _claim(file):
    if os.name != "nt":
        import fcntl

        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


def sweep(folder=None):
    """Only reclaim this user's marked, inactive scratch directories."""
    for scratch in Path(folder or tempfile.gettempdir()).glob(PREFIX + "*"):
        path = scratch / "lock"
        try:
            info = scratch.lstat()
            if not stat.S_ISDIR(info.st_mode) or (
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                continue
            if os.name != "nt" and info.st_uid != os.getuid():
                continue
            if not stat.S_ISREG(path.lstat().st_mode):
                continue
            with path.open("rb") as file:
                # A new lock is visible before its owner can flock() it. Only
                # contend for the lock once its owner has published the marker.
                if file.read(len(MARKER) + 1) != MARKER:
                    continue
                _claim(file)
            if os.name == "nt":
                path.unlink()  # Refused while its server holds the file open.
        except OSError:
            continue
        shutil.rmtree(scratch, ignore_errors=True)


class Run:
    """One execution. It belongs to the session, not to the client call that began it."""

    def __init__(self, work):
        self.started = monotonic()
        self.ended = None
        self.seen = False
        self.stopped = False
        self.task = asyncio.create_task(work)
        self.task.add_done_callback(self._finish)

    def _finish(self, task):
        self.ended = monotonic()
        if not task.cancelled():
            task.exception()  # Mark as seen. Sessions.result reports it.

    @property
    def active(self):
        return self.ended is None

    @property
    def seconds(self):
        return (self.ended or monotonic()) - self.started


class Session:
    def __init__(self, options):
        self.run = None
        self.ids = count()
        self.replies = {}
        self.loop = asyncio.get_running_loop()
        self.ready = self.loop.create_future()
        self.temp = tempfile.TemporaryDirectory(prefix=PREFIX, ignore_cleanup_errors=True)
        self.lock = _lock(Path(self.temp.name) / "lock")
        self.pipe, child = SPAWN.Pipe()
        self.process = SPAWN.Process(
            target=worker,
            args=(child, options.stata_path, options.edition, Path(self.temp.name),
                  options.log_dir, options.max_chars),
            daemon=True,
        )
        try:
            self.process.start()
        except BaseException:
            self.pipe.close()
            self._clean()
            raise
        finally:
            child.close()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        """Pass replies to the event loop. Ends when the worker does."""
        while True:
            try:
                message = json.loads(self.pipe.recv_bytes())
            except (EOFError, OSError, ValueError):
                message = None
            with suppress(RuntimeError):  # The loop may already be closed.
                self.loop.call_soon_threadsafe(self._deliver, message)
            if message is None:
                return

    def _deliver(self, message):
        if message is None:
            waiting = [self.ready, *self.replies.values()]
            self.replies.clear()
            for future in waiting:
                if not future.done():
                    future.set_exception(EOFError())
                    future.exception()
        elif not self.ready.done():
            self.ready.set_result(message)
        elif future := self.replies.pop(message.pop("id"), None):
            if not future.done():
                future.set_result(message)

    async def ask(self, do, **message):
        failure = await asyncio.shield(self.ready)
        if failure:
            return failure
        if do == "run" and self.run.stopped:
            return {"text": "Stopped before execution.", "error": False,
                    "details": {"state": "stopped"}}
        key = next(self.ids)
        future = self.replies[key] = self.loop.create_future()
        # The worker's control thread reads at once, also while Stata is busy.
        try:
            self.pipe.send_bytes(
                json.dumps({"id": key, "do": do, **message}, ensure_ascii=False).encode("utf-8")
            )
            return await future
        finally:
            self.replies.pop(key, None)

    def _clean(self):
        self.lock.close()
        self.temp.cleanup()

    def _stop(self):
        proc = self.process
        if proc.is_alive() and not (self.run and self.run.active) and self.ready.done():
            try:
                self.pipe.send_bytes(b"")
            except OSError:
                pass
            proc.join(0.5)
        if proc.is_alive():
            proc.terminate()
            proc.join(1)
        if proc.is_alive():
            proc.kill()
            proc.join(1)
        if proc.is_alive():
            raise OSError("Stata worker did not exit after termination.")
        # The pipe must stay open until the reader has left recv_bytes.
        self.reader.join(5)
        proc.close()

    async def close(self):
        await asyncio.to_thread(self._stop)
        if self.run:
            await asyncio.gather(self.run.task, return_exceptions=True)
        self.pipe.close()
        await asyncio.to_thread(self._clean)


class Sessions:
    def __init__(self, options):
        self.options = options
        self.active = {}
        self.closing = set()
        self.swept = False

    async def drop(self, name, session):
        if self.active.get(name) is session:
            del self.active[name]
            # A cancelled MCP request must not cancel the worker teardown.
            task = asyncio.create_task(session.close())
            self.closing.add(task)
            task.add_done_callback(self.closing.discard)
            await asyncio.shield(task)

    async def close(self):
        await asyncio.gather(
            *(self.drop(name, session) for name, session in list(self.active.items())),
            *self.closing, return_exceptions=True,
        )

    def find(self, name):
        if name not in self.active:
            raise ValueError(f"Unknown session: {name}")
        return self.active[name]

    async def manage(self, args):
        action = args.get("action", "list")
        if action != "list":
            name = args.get("session_id")
            if not name:
                raise ValueError(f"Provide session_id to {action} a session.")
            session = self.find(name)
            if action == "stop":
                return await self.stop(name, session)
            await self.drop(name, session)
            return f"Closed session {name}."
        states = {}
        for name, session in self.active.items():
            if not session.process.is_alive():
                states[name] = "stopped"
            else:
                states[name] = "busy" if session.run and session.run.active else "ready"
        return json.dumps(states, ensure_ascii=False)

    async def stop(self, name, session):
        run = session.run
        if not run or not run.active:
            return f"Nothing is running in session {name}."
        run.stopped = True
        # During startup ask("run") sees the flag before sending the code.
        # Keep the original run even if another has started by the time we wake.
        with suppress(TimeoutError):
            async with asyncio.timeout(STOP_WAIT):
                if session.ready.done():
                    with suppress(EOFError, OSError):
                        await session.ask("stop")
                await asyncio.wait({run.task})
        if run.active:
            return (
                f"Session {name} has not stopped yet. It may be inside one long "
                "calculation or waiting for another program. Check stata_status, "
                "or destroy the session and lose its data."
            )
        reply = await self.result(name, session, run)
        if reply["error"]:
            raise ValueError(f"Command in session {name} failed.\n{reply['text'][-TAIL_CHARS:]}")
        if reply["details"]["state"] == "finished":
            return f"Command in session {name} finished before it stopped.\n{reply['text'][-TAIL_CHARS:]}"
        return (
            f"Stopped the command in session {name}. Its data is still in memory.\n\n"
            f"End of its output:\n{reply['text'][-TAIL_CHARS:]}"
        )

    async def start(self, name):
        if not self.options.stata_path:
            raise ValueError("Set --stata-path or STATA_PATH to the Stata installation directory.")
        if len(self.active) >= self.options.max_sessions:
            stopped = [key for key, s in self.active.items() if not s.process.is_alive()]
            if stopped:
                raise ValueError(
                    "Session limit reached. Destroy a stopped session first: "
                    + ", ".join(stopped)
                )
            raise ValueError("Session limit reached. Destroy an unused session first.")
        if not self.swept:
            self.swept = True
            threading.Thread(target=sweep, daemon=True).start()
        session = self.active[name] = Session(self.options)
        return session

    async def execute(self, args):
        job = command(args)
        name = args.get("session_id", "default")
        session = self.active.get(name) or await self.start(name)
        if session.run and session.run.active:
            raise ValueError(
                f"Session {name} is busy. The new code was not run. {FOLLOW} "
                "Use another session_id for separate work."
            )
        earlier = None
        if session.run and not session.run.seen:
            earlier = await self.result(name, session, session.run)
            if earlier.get("fatal"):
                raise ValueError(f"The new code was not run. {earlier['text']}")
        run = session.run = Run(session.ask("run", job=job))
        # Neither this timeout nor a cancelled request stops Stata.
        await asyncio.wait({run.task}, timeout=args.get("timeout", RUN_WAIT))
        reply = await self.report(name, session, run)
        if earlier:
            reply["text"] = (
                f"[An earlier run {earlier['details']['state']} in the meantime. End of its output:]\n"
                f"{earlier['text'][-TAIL_CHARS:]}\n\n[This run:]\n{reply['text']}"
            )
        return reply

    async def status(self, args):
        name = args.get("session_id", "default")
        session = self.find(name)
        run = session.run
        if not run:
            return {"text": "Ready. Nothing has run yet.", "error": False}
        if run.active and args.get("wait_seconds"):
            await asyncio.wait({run.task}, timeout=args["wait_seconds"])
        return await self.report(name, session, run)

    async def report(self, name, session, run):
        if not run.active:
            return await self.result(name, session, run)
        recent, prompting = "", False
        if session.ready.done():
            with suppress(EOFError, OSError, TimeoutError):
                async with asyncio.timeout(5):
                    reply = await session.ask("peek")
                    recent, prompting = reply["text"].strip(), reply.get("prompting")
        if not run.active:
            return await self.result(name, session, run)
        text = f"Still running after {run.seconds:.0f}s. This is not an error. {FOLLOW}"
        if prompting:
            text = f"Still running after {run.seconds:.0f}s. {PROMPTING}"
        if recent:
            text += f"\n\nLatest output:\n{recent}"
        return {"text": text, "error": False, "details": {"state": "running"}, "run": run}

    async def result(self, name, session, run):
        run.seen = True
        try:
            reply = dict(run.task.result())
        except (EOFError, OSError, ValueError, TypeError, asyncio.CancelledError) as exc:
            await self.drop(name, session)
            raise ValueError(
                f"Session {name} stopped unexpectedly ({type(exc).__name__}). "
                "In-memory data was lost. Nothing was retried."
            ) from None
        if reply.get("fatal"):
            await self.drop(name, session)
        state = "failed" if reply["error"] else "finished"
        if reply["error"] and run.stopped and not reply.get("fatal") and any(
            line.strip() in {"--Break--", "KeyboardInterrupt"} for line in reply["text"].splitlines()
        ):
            state, reply["error"] = "stopped", False
        reply["details"] = {"state": state, **reply.get("details", {})}
        return {**reply, "run": run}
