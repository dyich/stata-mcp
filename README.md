# Stata MCP

[![Tests](https://github.com/dyich/stata-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/dyich/stata-mcp/actions/workflows/ci.yml) · [中文说明](README.zh-CN.md) · [Design and tests](docs/design.md)

Run Stata code and do-files from **Codex, Claude Code or Antigravity** using your local Stata installation. Each client starts the same installed command over stdio. Stata starts on the first execution in a session. You can leave VS Code closed.

**Preview.** CI runs the installed command against a simulated PyStata runtime on Windows and Linux. A [separate opt-in test](docs/design.md#check-with-stata) uses a licensed Stata installation. CI does not run Stata or the three vendor apps.

## Install once

You need [uv](https://docs.astral.sh/uv/), Git and a licensed local copy of Stata with [PyStata](https://www.stata.com/python/pystata17/install.html). Find the installation directory containing `utilities/pystata/config.py`. Use a Python version supported by your copy of Stata. The server requires Python 3.11 or later.

```sh
uv tool install --python 3.13 git+https://github.com/dyich/stata-mcp.git
uv tool dir --bin
```

Use the full path from the second command followed by `stata-mcp.exe` on Windows or `stata-mcp` on macOS and Linux. Check the launcher with `stata-mcp --version` if it is on your PATH. A plain `stata-mcp` waits for a client on stdin.

If you prefer to inspect a local copy first, use this installation route instead.

```sh
git clone https://github.com/dyich/stata-mcp.git
cd stata-mcp
uv tool install --python 3.13 .
```

## Connect a client

The examples use a fictional Windows username and Stata/MP. Change **both paths** and choose `mp`, `se` or `be`. You can also set `STATA_PATH` and `STATA_EDITION` in the server environment. Command arguments take precedence.

If you already have an HTTP entry named `stata-mcp`, keep a copy of its settings and replace just that entry. Remove its old URL and proxy arguments. Keep other servers. Restart the client after saving.

### Codex

In [Codex](https://developers.openai.com/codex/mcp/) use a local stdio server or set the following in `~/.codex/config.toml`.

```toml
[mcp_servers.stata-mcp]
command = 'C:/Users/alex/.local/bin/stata-mcp.exe'
args = ['--stata-path', 'C:/Program Files/Stata18', '--edition', 'mp']
```

### Claude Code

For a new user-level entry in [Claude Code](https://code.claude.com/docs/en/mcp), run the following command once. For an existing entry, use the JSON below in its original scope.

```sh
claude mcp add --transport stdio --scope user stata-mcp -- "C:/Users/alex/.local/bin/stata-mcp.exe" --stata-path "C:/Program Files/Stata18" --edition mp
```

### Antigravity and JSON clients

In [Antigravity](https://antigravity.google/docs/mcp/), open the MCP configuration. Merge only the `stata-mcp` entry into `mcpServers` if the object already exists.

```json
{
  "mcpServers": {
    "stata-mcp": {
      "command": "C:/Users/alex/.local/bin/stata-mcp.exe",
      "args": ["--stata-path", "C:/Program Files/Stata18", "--edition", "mp"]
    }
  }
}
```

## Try it

Ask the client to run the following checks in a fresh session.

> Use stata_run_selection with session_id demo to run `scalar answer = 6 * 7`. In a second call in demo, run `display answer`. Show the output, then destroy demo with stata_session.

Expect `42`. Tool discovery alone does not validate the Stata installation or license.

| Tool | Arguments | Behavior |
| --- | --- | --- |
| `stata_run_selection` | `selection` | Runs a UTF-8 snippet via Stata's `include`. Keeps the current directory unless specified. |
| `stata_run_file` | `file_path` | Runs an existing `.do` file unchanged. By default Stata changes to its parent directory. |
| `stata_session` | `action`, `session_id` | `list` returns session states. `destroy` stops one session, including any running command. |

Both execution tools accept `working_dir`, `session_id` (default `default`) and `timeout` (seconds, default 600 including startup). Prefer absolute paths. A relative file name is resolved against `working_dir` or the server launch directory. The directory change persists inside that session. Paths with quotes, newlines or Stata macro expansion characters are rejected.

Use explicit Stata commands such as `graph export "fit.png", replace` when you need a file. The server does not inject graph names or start a viewer.

## Session and data safety

- Each client process owns its sessions. Reuse a session for sequential work. Choose distinct IDs for parallel work. A busy session rejects overlapping calls. Use `--max-sessions` to change the per-server limit of four.
- Workers stay alive until destroyed or disconnected. Timeout, cancellation or process loss discards that session's unsaved state. Check any partial output files before retrying. No command is replayed automatically.
- The default preview shows up to about 40,000 characters from the start and end. Adjust `--max-chars` or set `--log-dir` to keep full text output. Temporary captures are cleaned up on normal completion. Your own Stata logs and saved files follow your script.
- Run only trusted code. Stata runs as your OS user and can modify files or launch external programs. Different sessions can still write to the same files. Returned results go to your MCP client and may be sent to its model provider.

For updates, run `uv tool upgrade stata-mcp` for a Git installation. To remove the tool, first remove its MCP entry, then run `uv tool uninstall stata-mcp`.

See [design, verification and attribution](docs/design.md) for the issue history and implementation notes. This is an independent project and is unaffiliated with StataCorp.
