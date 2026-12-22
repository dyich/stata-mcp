"""Check the wrapper's commands and model a stateful runtime, without parsing Stata."""

import os
import sys
import time
from pathlib import Path

from . import config

value = "empty"


def show(text):
    config.buffer.append(text)


def run(command, *, echo, inline):
    global value
    assert not echo and not inline and not config.streaming
    config.broken = False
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
    elif code == "local modules":
        from config import local_setting
        from stata import local_value

        result = f"{local_setting} {local_value} {os.environ['MPLBACKEND']}"
    elif code == "matplotlib loaded":
        result = str("matplotlib" in sys.modules)
    elif code == "draw":
        import matplotlib.pyplot as plt

        line, = plt.plot([1, 2])
        result = f"{line.get_linewidth()} {os.environ['MPLBACKEND']}"
        plt.show()
    elif code == "slow":
        (config.root / "busy").write_text(str(os.getpid()), encoding="ascii")
        for i in range(600):
            show(f"step {i}\n")
            time.sleep(0.1)  # Like a native call, this leaves PyStata's own frame on top.
            if config.broken:
                raise SystemError("--Break--\nr(1);")
        result = "late"
    elif code == "brief":
        show("first half\n")
        time.sleep(2)
        result = "second half"
    elif code == "flood":
        for i in range(2000):
            show(f"line {i}\r\n")
            if i % 100 == 0:
                time.sleep(0.01)
        result = "end"
    elif code.startswith("graphs "):
        config.graphs += code.split()[1:]
        result = "drawn"
    elif code == "executed":
        result = "\n".join(config.executed)
    elif code == "bad":
        show("before error\n")
        raise SystemError("variable x not found\nr(111);")
    elif code == "crash":
        os._exit(9)
    elif code == "length":
        result = "begin" + "测" * 50000 + "end"
    else:
        result = f"{verb} {code}"
    show(result + "\n")
