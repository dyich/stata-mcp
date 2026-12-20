"""Check the wrapper's commands and model a stateful runtime, without parsing Stata."""

import os
import sys
import time
from pathlib import Path

from . import config

value = "empty"


def run(command, *, echo, inline):
    global value
    assert not echo and not inline
    verb, literal = command.split(" ", 1)
    assert literal.startswith('"') and literal.endswith('"'), command
    path = Path(literal[1:-1])
    if verb == "cd":
        os.chdir(path)
        return
    assert verb in {"include", "do"}
    code = path.read_text(encoding="utf-8").strip()
    if code.startswith("store "):
        value = code[6:]
        result = value
    elif code == "get":
        result = value
    elif code == "cwd":
        result = str(Path.cwd())
    elif code == "pid":
        result = str(os.getpid())
    elif code == "python":
        import jsonschema
        result = "\n".join((sys.executable, sys.prefix, jsonschema.__file__))
    elif code == "slow":
        (config.root / "busy").write_text(str(os.getpid()), encoding="ascii")
        time.sleep(60)
        result = "late"
    elif code == "bad":
        print("before error", file=config.stream)
        raise SystemError("variable x not found\nr(111);")
    elif code == "crash":
        os._exit(9)
    elif code == "length":
        result = "begin" + "测" * 50000 + "end"
    else:
        result = f"{verb} {code}"
    print(result, file=config.stream)
