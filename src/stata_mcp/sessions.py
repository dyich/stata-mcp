"""One isolated process per active Stata session."""

import asyncio
import json
import multiprocessing
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .engine import _quoted, worker

SPAWN = multiprocessing.get_context("spawn")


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


class Session:
    def __init__(self, options):
        self.pending = None
        self.ready = False
        self.temp = tempfile.TemporaryDirectory(prefix="stata-mcp-", ignore_cleanup_errors=True)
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
            self.temp.cleanup()
            raise
        finally:
            child.close()

    def exchange(self, job):
        if not self.ready:
            startup = json.loads(self.pipe.recv_bytes())
            if startup:
                return startup
            self.ready = True
        self.pipe.send_bytes(json.dumps(job, ensure_ascii=False).encode("utf-8"))
        return json.loads(self.pipe.recv_bytes())

    def _stop(self):
        proc = self.process
        if proc.is_alive() and self.pending is None and self.ready:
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
        proc.close()

    async def close(self):
        # Terminating the worker wakes recv_bytes. The parent end must stay
        # open until the executor thread has actually left exchange().
        await asyncio.to_thread(self._stop)
        if self.pending is not None:
            await asyncio.gather(self.pending, return_exceptions=True)
        self.pipe.close()
        await asyncio.to_thread(self.temp.cleanup)


class Sessions:
    def __init__(self, options):
        self.options = options
        self.active = {}
        self.closing = set()
        # Even when every pipe is waiting on Stata, the default executor must
        # still have threads available for termination and scratch cleanup.
        self.exchanges = ThreadPoolExecutor(max_workers=options.max_sessions)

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
            *(self.drop(name, session) for name, session in self.active.items()),
            *self.closing, return_exceptions=True,
        )
        self.exchanges.shutdown(wait=False)

    async def manage(self, args):
        if args.get("action", "list") == "destroy":
            name = args.get("session_id")
            if not name:
                raise ValueError("Provide session_id to destroy a session.")
            if name not in self.active:
                raise ValueError(f"Unknown session: {name}")
            await self.drop(name, self.active[name])
            return f"Closed session {name}."
        states = {}
        for name, session in self.active.items():
            if not session.process.is_alive():
                states[name] = "stopped"
            else:
                states[name] = "busy" if session.pending is not None else "ready"
        return json.dumps(states, ensure_ascii=False)

    async def run(self, args):
        job = command(args)
        name = args.get("session_id", "default")
        seconds = args.get("timeout", 600)
        session = self.active.get(name)
        if session is None:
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
            session = self.active[name] = Session(self.options)
        if session.pending is not None:
            raise ValueError(f"Session {name} is busy. Wait or use another session_id.")
        try:
            async with asyncio.timeout(seconds):
                session.pending = asyncio.get_running_loop().run_in_executor(
                    self.exchanges, session.exchange, job
                )
                reply = await asyncio.shield(session.pending)
        except TimeoutError:
            await self.drop(name, session)
            raise ValueError(
                f"Timed out after {seconds}s. Session {name} was stopped and its memory was lost. "
                "Nothing was retried."
            ) from None
        except asyncio.CancelledError:
            await self.drop(name, session)
            raise
        except (EOFError, OSError, ValueError, TypeError) as exc:
            await self.drop(name, session)
            raise ValueError(
                f"Session {name} stopped unexpectedly ({type(exc).__name__}). "
                "In-memory data was lost. Nothing was retried."
            ) from None
        session.pending = None
        if reply.get("fatal"):
            await self.drop(name, session)
        return reply
