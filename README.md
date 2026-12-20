# Stata MCP

[![Tests](https://github.com/dyich/stata-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/dyich/stata-mcp/actions/workflows/ci.yml) · [中文说明](README.zh-CN.md) · [Design and tests](docs/design.md)

Run Stata code and do-files from **Codex, Claude Code or Antigravity** using your local Stata installation. Each client starts the same installed command over stdio. Stata starts on the first execution in a session. You can leave VS Code closed.

**Preview.** CI runs the installed command against a simulated PyStata runtime on Windows and Linux. A [separate opt-in test](docs/design.md#check-with-stata) uses a licensed Stata installation. CI does not run Stata or the three vendor apps.

## Install in your existing Python environment

The default setup uses the same Python for the MCP server, each PyStata worker and Stata's `python:` commands. To use packages you already have in Anaconda, open Anaconda Prompt and select the environment that contains them.

You need Git, Python 3.11+ supported by your Stata release and a licensed copy of Stata with [PyStata](https://www.stata.com/python/pystata17/install.html). Locate the Stata directory containing `utilities/pystata/config.py`. Stata MCP requires the Python `mcp` package 2.3 or later within 2.x. Check for conflicts first if another application requires 1.x.

```sh
python -c "import sys; print(sys.executable)"
python -m pip install git+https://github.com/dyich/stata-mcp.git
python -P -m stata_mcp --version
```

Use the Python path printed above as your client's `command`. The absolute path keeps the choice stable when a desktop app starts outside your shell. `-P` keeps Python from automatically putting the launch directory first on its import path. From a checkout, use `python -m pip install .` in place of the Git URL command.

**Migrating from uv?** `uv tool install --python …` creates an isolated environment even when you select a Conda interpreter. Update each client that uses the old launcher, restart it and verify the package paths below. Once the old sessions are closed, remove only that tool with `uv tool uninstall stata-mcp`.

## Connect a client

The examples use Anaconda and Stata/MP on Windows. Change **both paths** and choose `mp`, `se` or `be`. You can also set `STATA_PATH` and `STATA_EDITION` in the server environment. Command arguments take precedence.

For an existing entry, edit only `stata-mcp`. Replace any old URL and proxy arguments. Restart the client after saving.

### Codex

In [Codex](https://developers.openai.com/codex/mcp/) use a local stdio server or set the following in `~/.codex/config.toml`.

```toml
[mcp_servers.stata-mcp]
command = 'C:/Users/alex/anaconda3/python.exe'
args = ['-P', '-m', 'stata_mcp', '--stata-path', 'C:/Program Files/Stata18', '--edition', 'mp']
```

### Claude Code

For a new user-level entry in [Claude Code](https://code.claude.com/docs/en/mcp), run the following command once. For an existing entry, use the JSON below in its original scope.

```sh
claude mcp add --transport stdio --scope user stata-mcp -- "C:/Users/alex/anaconda3/python.exe" -P -m stata_mcp --stata-path "C:/Program Files/Stata18" --edition mp
```

### Antigravity and JSON clients

In [Antigravity](https://antigravity.google/docs/mcp/), open the MCP configuration. Merge only the `stata-mcp` entry into `mcpServers` if the object already exists.

```json
{
  "mcpServers": {
    "stata-mcp": {
      "command": "C:/Users/alex/anaconda3/python.exe",
      "args": ["-P", "-m", "stata_mcp", "--stata-path", "C:/Program Files/Stata18", "--edition", "mp"]
    }
  }
}
```

## Try it

Ask the client to run the following checks in a fresh session.

> Use stata_run_selection with session_id demo to run `scalar answer = 6 * 7`. In a second call in demo, run `display answer`. Show the output, then destroy demo with stata_session.

Expect `42`. Tool discovery alone does not validate the Stata installation or license.

To verify which packages Stata sees, run these lines with `stata_run_selection`. The second line assumes you already have NumPy and pandas.

```stata
python: import sys; print(sys.executable)
python: import numpy, pandas; print(numpy.__file__); print(pandas.__file__)
```

| Tool | Arguments | Behavior |
| --- | --- | --- |
| `stata_run_selection` | `selection` | Runs a UTF-8 snippet via Stata's `include`. Keeps the current directory unless specified. |
| `stata_run_file` | `file_path` | Runs an existing `.do` file unchanged. By default Stata changes to its parent directory. |
| `stata_session` | `action`, `session_id` | `list` returns session states. `destroy` stops one session, including any running command. |

Both execution tools accept `working_dir`, `session_id` (default `default`) and `timeout` (1–86,400 seconds, default 600 including startup). Session names can contain up to 128 characters, including Chinese and spaces. Blank names and control characters are rejected.

Prefer absolute paths. A relative file name is resolved against `working_dir` or the server launch directory. The directory change persists inside that session. Paths with quotes, newlines, Stata macro expansion characters or literal backslashes in POSIX filenames are rejected. Windows path separators work as usual.

Use explicit Stata commands such as `graph export "fit.png", replace` when you need a file. The server does not inject graph names or start a viewer.

## Session and data safety

- Each client process owns its sessions. Reuse a session for sequential work. Choose distinct IDs for parallel work. A busy session rejects overlapping calls. Use `--max-sessions` to change the per-server limit of four.
- Workers stay alive until destroyed or disconnected. Timeout, cancellation or process loss discards that session's unsaved state. Check any partial output files before retrying. No command is replayed automatically.
- The default preview shows about 40,000 characters from the start and end, counting each CRLF as one newline. Adjust `--max-chars` or set `--log-dir` to keep full, timestamped logs. Each call uses separate temporary files. If a file is locked, cleanup is attempted again when the session ends.
- Both execution tools return the same preview in `content[0].text` and `structuredContent.output`, including Stata error messages. Clients that prefer structured results can also read `session_id`, `duration_ms`, `truncated` and, when logging is enabled, `output_file`. Your own Stata logs and saved files follow your script.
- Run only trusted code. Stata runs as your OS user and can modify files or launch external programs. Different sessions can still write to the same files. Returned results go to your MCP client and may be sent to its model provider.

Using the same interpreter, update with `python -m pip install --upgrade git+https://github.com/dyich/stata-mcp.git`. To uninstall, remove the client entry and run `python -m pip uninstall stata-mcp`.

See [design, verification and attribution](docs/design.md) for the issue history and implementation notes. This is an independent project and is unaffiliated with StataCorp.
