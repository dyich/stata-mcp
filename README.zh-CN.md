# Stata MCP

[![测试](https://github.com/dyich/stata-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/dyich/stata-mcp/actions/workflows/ci.yml) · [English](README.md) · [设计与测试](docs/design.md)

在 Codex、Claude Code 或 Antigravity 里直接运行本机 Stata。三个客户端可以共用一份安装。客户端通过标准输入输出（stdio）启动程序，首次执行代码时才加载 Stata。无需打开 VS Code、安装编辑器扩展或启动 HTTP 服务。

**当前为预览版。** GitHub Actions 在 Windows 和 Linux 上启动真实的 MCP 命令，模拟 PyStata 执行。真实 Stata 和三款客户端的桌面界面需另行验证。

## 默认安装到已有的 Python 环境

MCP 服务、PyStata 工作进程和 Stata 的 `python:` 命令默认共用启动服务的 Python。想直接使用 Anaconda 里已有的包，就在 Anaconda Prompt 中切换到装有这些包的环境，再执行下面的命令。

需要 Git、与本机 PyStata 兼容的 Python 3.11 或更高版本，以及已授权的本机 Stata。确认 Stata 安装目录下有 `utilities/pystata/config.py`。本项目依赖 Python 的 `mcp` 包 2.3 及以上的 2.x 版本。如果同一环境内有程序要求 1.x，请先检查依赖冲突。

```sh
python -c "import sys; print(sys.executable)"
python -m pip install git+https://github.com/dyich/stata-mcp.git
python -P -m stata_mcp --version
```

将第一条命令显示的 Python 完整路径填入客户端的 `command`。即使从桌面打开客户端，也会使用这个解释器。最后一条命令可以核对版本和解释器路径。`-P` 可以避免 Python 自动把启动目录放在模块搜索路径的首位。如果已下载源码，可在项目根目录用 `python -m pip install .` 代替第二条命令。

**从旧版 uv 安装迁移**。即使指定 Anaconda 的解释器，`uv tool install --python …` 也会创建独立环境。先按下文修改所有使用旧启动程序的客户端，重启后核对包路径。确认旧会话已关闭，再用 `uv tool uninstall stata-mcp` 移除旧工具及其专用环境。

## 配置

下文以 Windows 上的 Anaconda 和 Stata/MP 为例。把 `command` 改为刚刚查到的 Python 路径，把 `--stata-path` 后面的值改为包含 `utilities` 的 Stata 安装目录。按实际版本填写 `mp`、`se` 或 `be`。也可以在客户端环境中设置 `STATA_PATH` 和 `STATA_EDITION`，命令行参数优先。

已有同名服务时，只更新该客户端的 `stata-mcp` 条目，移除旧的 URL 和代理参数。保存后重启客户端。

### Codex

在 [Codex](https://developers.openai.com/codex/mcp/) 中添加本地 stdio 服务，或修改 `~/.codex/config.toml` 中对应的配置。每个服务器名只保留一段。

```toml
[mcp_servers.stata-mcp]
command = 'C:/Users/alex/anaconda3/python.exe'
args = ['-P', '-m', 'stata_mcp', '--stata-path', 'C:/Program Files/Stata18', '--edition', 'mp']
```

### Claude Code

[Claude Code](https://code.claude.com/docs/en/mcp) 用户可用 `claude mcp get stata-mcp` 查看已有条目的作用范围。已有同名服务时，按下方 JSON 更新原条目。仅在首次添加时运行以下命令。

```sh
claude mcp add --transport stdio --scope user stata-mcp -- "C:/Users/alex/anaconda3/python.exe" -P -m stata_mcp --stata-path "C:/Program Files/Stata18" --edition mp
```

### Antigravity 和其他 JSON 客户端

在 [Antigravity](https://antigravity.google/docs/mcp/) 的 MCP 配置页打开当前配置文件。若已有 `mcpServers`，只合并其中的 `stata-mcp`。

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

## 检查连接

可以把下面这段话交给客户端。

> 用 stata_run_selection 在名为 demo 的新会话中运行 `scalar answer = 6 * 7`。用相同的 session_id 再单独运行 `display answer`。把输出给我看，最后用 stata_session 销毁 demo 会话。

第二次调用应返回 `42`。工具能列出只说明 MCP 已启动，执行成功才能确认 Stata 路径、版本和授权可用。

用 `stata_run_selection` 执行下面的 Stata 命令，核对解释器和库的实际路径。第二行适用于已经安装 NumPy 和 pandas 的环境。

```stata
python: import sys; print(sys.executable)
python: import numpy, pandas; print(numpy.__file__); print(pandas.__file__)
```

| 工具 | 主要参数 | 功能 |
| --- | --- | --- |
| `stata_run_selection` | `selection` | 用 `include` 执行 UTF-8 代码片段。默认沿用会话当前目录。 |
| `stata_run_file` | `file_path` | 用 `do` 执行原始文件。默认切换到该文件所在目录。 |
| `stata_session` | `action`、`session_id` | `list` 查看状态，`destroy` 结束指定会话并释放内存。 |

前两个工具还支持 `working_dir`、`session_id` 和 `timeout`。推荐提供绝对路径。相对文件名从指定的 `working_dir` 解析，省略时从 MCP 启动目录解析。Stata 目录切换会延续到该会话的下次调用。路径可以带中文和空格，不能含双引号、换行、美元符号或反引号。Windows 的反斜杠路径分隔符可以正常使用，Linux 和 macOS 上的文件名不能包含反斜杠。

## 会话、日志和图形

- 默认会话名是 `default`，最长 128 个字符，支持中文和空格，不能全为空白或包含控制字符。同一个服务进程内，指定相同会话名可以继续使用内存里的数据和全局宏。不同客户端各自启动进程，即使会话名相同，也不会共享内存。会话间仍能读写同一磁盘文件。
- 同一会话正在执行时，新请求会收到忙碌提示。需要并行时换一个会话名。每个进程默认最多 4 个会话，可用 `--max-sessions` 调整。会话会保留到手动销毁或服务退出。
- `timeout` 可设为 1 至 86,400 秒，默认 600 秒，包含首次加载时间。客户端自身也可能有超时限制。超时、取消或执行进程崩溃会丢失该会话未保存的内存状态。程序不会自动重跑。重试前请检查已经写出的文件。
- 长输出默认保留首尾约 40,000 个字符，Windows 换行计为一个字符。可用 `--max-chars` 调整。每次调用使用独立的临时文件，遇到文件占用时会在会话结束时再次尝试清理。配置 `--log-dir` 可保留带时间戳的完整日志。程序不会主动关闭你的 Stata 日志。
- 两个执行工具会把同一份输出预览放进 `content[0].text` 和 `structuredContent.output`，包括 Stata 报错。优先读取结构化结果的客户端也能看到正文，并可读取会话名 `session_id`、耗时 `duration_ms`、截断标记 `truncated` 和启用日志时的文件路径 `output_file`。
- 需要保存图形时，在脚本中明确写出 `graph export "fit.png", replace` 等命令。程序会保留脚本原本的作图和命名行为。

只运行可信代码。Stata 使用本机账户权限，可以读写文件和执行外部命令。MCP 输出会交给客户端，客户端可能将结果发给模型服务商。处理敏感数据时请控制输出范围。

使用同一个 Python 执行 `python -m pip install --upgrade git+https://github.com/dyich/stata-mcp.git` 即可更新。卸载时先移除相应的客户端配置，再执行 `python -m pip uninstall stata-mcp`。

[设计记录](docs/design.md)列出了参考项目、对应问题和可选的真机测试。此项目由社区独立维护，与 StataCorp 无隶属关系。
