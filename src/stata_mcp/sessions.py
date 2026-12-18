"""One isolated process per active Stata session."""

import asyncio
import json
import multiprocessing
import tempfile
from pathlib import Path

from .engine import worker

SPAWN = multiprocessing.get_context("spawn")


def command(args):
    folder = args.get("working_dir")
    cwd = Path(folder).expanduser().resolve() if folder else None
    if cwd and not cwd.is_dir():
        raise NotADirectoryError(f"Working directory does not exist: {cwd}")
    if "file_path" in args:
        path = ((cwd or Path.cwd()) / Path(args["file_path"]).expanduser()).resolve()
        if not path.is_file() or path.suffix.lower() != ".do":
            raise ValueError(f"Expected an existing .do file: {path}")
        return {"file": str(path), "cwd": str(cwd or path.parent)}
    return {"code": args["selection"], "cwd": str(cwd) if cwd else None}


class Session:
    def __init__(self, options):
        self.busy = False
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

    def close(self):
        proc = self.process
        if proc.is_alive() and self.ready and not self.busy:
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
        proc.join()
        self.pipe.close()
        proc.close()
        self.temp.cleanup()


class Sessions:
    def __init__(self, options):
        self.options = options
        self.active = {}

    def drop(self, name, session):
        if self.active.get(name) is session:
            del self.active[name]
            session.close()

    def close(self):
        for name, session in list(self.active.items()):
            self.drop(name, session)

    def manage(self, args):
        if args.get("action", "list") == "destroy":
            name = args.get("session_id")
            if not name:
                raise ValueError("Provide session_id to destroy a session.")
            if name not in self.active:
                raise ValueError(f"Unknown session: {name}")
            self.drop(name, self.active[name])
            return f"Closed session {name}."
        states = {}
        for name, session in self.active.items():
            if not session.process.is_alive():
                states[name] = "stopped"
            else:
                states[name] = "busy" if session.busy else "ready"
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
                raise ValueError("Session limit reached. Destroy an unused session first.")
            session = self.active[name] = Session(self.options)
        if session.busy:
            raise ValueError(f"Session {name} is busy. Wait or use another session_id.")
        session.busy = True
        try:
            async with asyncio.timeout(seconds):
                reply = await asyncio.to_thread(session.exchange, job)
            if reply.get("fatal"):
                self.drop(name, session)
            return reply
        except TimeoutError:
            self.drop(name, session)
            raise ValueError(
                f"Timed out after {seconds}s. Session {name} was stopped and its memory was lost. "
                "Nothing was retried."
            ) from None
        except asyncio.CancelledError:
            self.drop(name, session)
            raise
        except (EOFError, OSError, ValueError, TypeError):
            self.drop(name, session)
            raise ValueError(
                f"Session {name} stopped unexpectedly. In-memory data was lost. Nothing was retried."
            ) from None
        finally:
            session.busy = False
