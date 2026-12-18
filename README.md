# Stata MCP

Run Stata on your own computer from Codex, Claude Code or Antigravity. This project uses the MCP stdio transport. The client starts a local command and a session loads PyStata on its first execution.

在本机运行 Stata 代码和 `.do` 文件。客户端直接启动程序，首次执行时才加载 Stata。使用本机已有的 Stata 和 PyStata，无需 VS Code、编辑器扩展或常驻 HTTP 服务。

## Design

- Keep the familiar `stata_run_selection`, `stata_run_file` and `stata_session` tool names.
- Keep state within each session. Start separate processes for separate sessions.
- Pass existing do-files to Stata unchanged. Keep users’ named logs open and leave graph export under their control.
- Keep diagnostics off the MCP output stream. Stop session processes when the client disconnects.

This independent project takes inspiration from [hanlulong/stata-mcp](https://github.com/hanlulong/stata-mcp) and follows the local installation model of [Colab MCP Plus](https://github.com/dyich/colab-mcp-plus). It is unaffiliated with StataCorp.
