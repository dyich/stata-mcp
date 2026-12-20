# Design and verification

The MCP client owns one stdio process. That process serves tool discovery, validates arguments and owns a map from session IDs to worker processes. Each worker imports the PyStata shipped with the configured installation. The server does not open a network socket, register a background service, inspect editor settings or redistribute Stata.

### Python selection

Point the client at the Python executable that owns your packages and pass `-P -m stata_mcp`. The server uses Python's `spawn` start method, so each worker starts with the same interpreter and package search path. The worker adds the selected Stata installation's utility directories for PyStata. Session memory remains separate. The server does not activate Conda, search for a different Python on PATH or change Stata's persistent Python settings.

The simulated worker reports its executable, environment prefix and the location of an imported package to the test client. The live test also runs Python inside Stata. Use `python -P -m stata_mcp --version` to check the launcher without starting Stata.

When available, the worker turns off PyStata's streaming display for that process. Its polling thread can temporarily redirect Python's standard output while a command runs. The MCP client receives the captured output when the command finishes. Stata's saved settings and named logs are unchanged.

### Why these decisions matter

| Report from the editor extension | Behavior in this project | Where to check |
| --- | --- | --- |
| [Workers survive window close](https://github.com/hanlulong/stata-mcp/issues/69) | Start workers only on execution. Close them on disconnect. A worker monitors the parent process even when Stata is busy. | Normal exit, mid-command EOF and forced parent termination tests |
| [Port conflicts on Windows](https://github.com/hanlulong/stata-mcp/issues/64) | Use stdio for MCP and private pipes for workers. No port lookup or port reclamation. | [Server](../src/stata_mcp/server.py) |
| [State across scripts](https://github.com/hanlulong/stata-mcp/issues/51) | Reuse the same worker for a session. Keep each client's session registry in its own process. | Lazy session and isolation tests |
| [Working directory](https://github.com/hanlulong/stata-mcp/issues/36), [spaces](https://github.com/hanlulong/stata-mcp/issues/52), [Chinese names](https://github.com/hanlulong/stata-mcp/issues/24) | Pass absolute, quoted paths to Stata. Use a temporary UTF-8 include for snippets. Run existing do-files in place without rewriting them. | File path, directory and long selection tests |
| [Interference with named logs](https://github.com/hanlulong/stata-mcp/issues/63) | Capture output using [PyStata's output API](https://www.stata.com/python/pystata17/config.html). Leave Stata log commands to user code. | Simulated output tests and the opt-in named log check |
| [Long regressions](https://github.com/hanlulong/stata-mcp/issues/43), [stopping a run](https://github.com/hanlulong/stata-mcp/issues/38) | Set a per-call timeout. A cancellation or timeout terminates only that worker and discards its state. A different session can keep working. | Timeout, cancellation and crash tests |

The tests cover this implementation. They do not reproduce every environment in the original issue reports.

### Verify the package

From a checkout, install the test dependencies into your selected development Python and exercise both the module and the console command.

```sh
python -m pip install ".[test]"
python -m pytest -q
```

[CI](../.github/workflows/ci.yml) uses Windows and Ubuntu with Python 3.11 and 3.13. It starts the package entry point, sends JSON-RPC over real pipes, and checks tool calls with synthetic protocol fixtures. The fake installation implements a small set of commands for lifecycle tests. It cannot check Stata syntax, licensing, graph rendering or the behavior of proprietary clients.

### Check with Stata

On a machine with a licensed installation, set the two environment variables below in the test shell. Change the path and edition first. Run from a checkout.

```powershell
$env:STATA_MCP_TEST_ROOT = 'C:\Program Files\Stata18'
$env:STATA_EDITION = 'mp'
python -m pytest -q -k test_live_stata
```

The live test creates a fresh process, three synthetic observations and a temporary directory. It checks output, state across calls, a named log, a Unicode do-file path, PNG export and a Stata error code. It does not connect to an existing session. Confirm the test reports a pass. An unset test root causes a skip.

### Limits

- The worker boundary isolates Stata memory. It does not sandbox access to your computer. Never grant untrusted users access to this command.
- Explicit graph export keeps scripts in control of file names. No editor viewer or automatic graph renaming is included.
- Closed sessions cannot be resumed. Save important work on disk. Abrupt OS shutdown may leave temporary files behind.
- Windows and Linux get protocol coverage in CI. Other systems and individual Stata releases need local verification.

### Credits

The three tool names and parameter conventions follow [hanlulong/stata-mcp](https://github.com/hanlulong/stata-mcp/tree/5b053cb63e7dfaa095a495fc8fc45683530b213b) by Lu Han. Its [MIT notice](../notices/hanlulong-stata-mcp.txt) is retained here. This repository has independent history and implements the execution and lifecycle code separately.

The discovery compatibility adapter in [server.py](../src/stata_mcp/server.py) adapts the approach in [dyich/colab-mcp-plus](https://github.com/dyich/colab-mcp-plus/blob/f77d5be053eb6cfded9885170b8c5bb58a27f988/src/colab_mcp/__init__.py). It limits default metadata to versionless discovery. See the [Apache 2.0 notice](../notices/colab-mcp-plus.txt). The notices cover the referenced components.
