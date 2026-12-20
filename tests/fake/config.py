"""A PyStata test double, imported only inside a test's temporary installation."""

from pathlib import Path

root = Path(__file__).resolve().parents[2]
stream = None
streaming = True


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


def set_output_file(path, replace):
    global stream
    assert not streaming
    assert not replace
    stream = open(path, "x", encoding="utf-8")


def close_output_file():
    stream.close()
