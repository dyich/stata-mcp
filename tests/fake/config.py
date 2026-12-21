"""A PyStata test double, imported only inside a test's temporary installation."""

from pathlib import Path
from types import SimpleNamespace

root = Path(__file__).resolve().parents[2]
streaming = True
stoutputf = None
buffer = []
executed = []
graphs = []
macros = {}
broken = False


def init(edition, splash):
    assert edition in {"mp", "se", "be"}
    assert splash is False
    print("simulated native startup noise", flush=True)
    with (root / "started").open("a", encoding="utf-8") as file:
        file.write(edition + "\n")


def set_streaming_output(flag, perm=False):
    global streaming
    assert not perm
    streaming = flag != "off"


def get_encode_str(text):
    return text.encode()


def get_output():
    """Hand over the text once, as PyStata does."""
    text = "".join(buffer)
    buffer.clear()
    return text


def execute(command, echo):
    command = command.decode()
    executed.append(command)
    if command == "quietly _gr_list on":
        graphs.clear()
    elif command == "quietly _gr_list list":
        macros["r(_grlist)"] = " ".join(graphs)
    elif command.startswith("quietly graph export"):
        name = command.split("name(")[1].split(")")[0]
        Path(command.split('"')[1]).write_bytes(b"picture of " + name.encode())
    return 0


def set_break():
    global broken
    broken = True


stlib = SimpleNamespace(StataSO_Execute=execute, StataSO_SetBreak=set_break)
