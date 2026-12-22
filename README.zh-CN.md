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
| `stata_status` | `session_id`、`wait_seconds` | 运行中查看最新输出，结束后可重复获取结果和图片。 |
| `stata_session` | `action`、`session_id` | `list` 查看会话，`stop` 请求中断当前命令，`destroy` 销毁会话并丢弃未保存的状态。 |

前两个工具还支持 `working_dir`、`session_id` 和 `timeout`。推荐提供绝对路径。相对文件名从指定的 `working_dir` 解析，省略时从 MCP 启动目录解析。Stata 目录切换会延续到该会话的下次调用。路径可以带中文和空格，不能含双引号、换行、美元符号或反引号。Windows 的反斜杠路径分隔符可以正常使用，Linux 和 macOS 上的文件名不能包含反斜杠。

## 长任务和中断（从 0.4.0 起）

`timeout` 现在控制一次调用等待回复的时间，默认 50 秒，包含首次加载，可设为 1 至 86,400 秒。返回 `running` 后任务继续执行。用同一个 `session_id` 调用 `stata_status` 查看结果，避免重复提交。`wait_seconds` 默认为 0，可设为 0 至 1,800 秒。建议每次等待都短于客户端自身的超时限制。

例如，要在 `demo` 中跑一段耗时较长的代码，可以让客户端这样做。

> 在 demo 会话中运行代码。如果仍在执行，每次用 stata_status 等待最多 30 秒，直到返回结果。不要重复运行原代码。

取消单次请求后，只要客户端仍与服务保持连接，任务就会继续。要停止计算，用 `stata_session` 的 `stop`。某些计算需要等一段时间才能中断。已经执行的数据修改和文件写入不会回滚。可用 `stata_status` 确认最终结果。新任务会替换上次结果，如果上次结果还没读过，新回复会附上那次输出的末尾。

尽量避免 `pause`、`_request()` 和需要键盘输入的程序。即使 `program` 内的命令没有回显，`stata_status` 也会根据停留的提示符判断是否可能在等输入。在提供相应接口的 Stata 版本中，`stop` 会尝试解除等待。

Windows 下，`stop` 可以中断带宏、命令前缀、循环或长输出的 `shell` 命令。它只会终止本次运行中由工作进程直接启动且能唯一确定的 `cmd.exe /c` 及其子进程，这些进程未保存的工作可能丢失。内置 `winexec` 启动的程序会被排除。如果仍有多个候选进程，或本次运行中检测到 Python 使用 `shell=True`，服务会跳过自动终止。请用 `stata_status` 确认结果。

## 会话、日志和图形

- 默认会话名是 `default`，最长 128 个字符，支持中文和空格，不能全为空白或包含控制字符。同一个服务进程内，指定相同会话名可以继续使用内存里的数据和全局宏。不同客户端各自启动进程，即使会话名相同，也不会共享内存。会话间仍能读写同一磁盘文件。
- 同一会话正在执行时，新请求会收到忙碌提示。需要并行时换一个会话名。每个进程默认最多 4 个会话，可用 `--max-sessions` 调整。会话会保留到手动销毁或服务退出。
- 客户端断开连接、进程退出或执行 `destroy` 会丢失未保存的会话状态。请及时保存重要数据。程序不会自动重跑。
- 长输出默认保留首尾约 40,000 个字符，Windows 换行计为一个字符。可用 `--max-chars` 调整。配置 `--log-dir` 可把捕获到的输出写入带时间戳的日志。会话结束时会清理临时目录。程序不会主动关闭你的 Stata 日志。
- 执行和查询结果的正文位于 `content[0].text`。纯文本结果还提供 `structuredContent.output`、`session_id`、`duration_ms` 和 `state`（`running`、`finished`、`failed` 或 `stopped`），适用时另有 `truncated` 和 `output_file`。带图片的结果省略 `structuredContent`，避免部分客户端隐藏图片。
- 执行代码时，Python 优先在 Stata 当前工作目录查找模块。默认情况下，do 文件可以直接导入同目录的 `config.py`、`stata.py` 等文件。请只在可信目录中运行。已导入的模块仍会保留在 Python 缓存里。
- Stata 作图后直接返回 PNG，一次画多张图时请分别指定 `name()`。Matplotlib 在会话中首次导入时读取当时工作目录的 `matplotlibrc` 等设置。当前进程默认在 `plt.show()` 或代码结束时收集 Matplotlib 图片，每次最多返回 10 张。另行启动的 Python 子进程默认使用 `Agg`，请在子进程中用 `plt.savefig(...)` 保存图片。已有的 `MPLBACKEND` 设置优先。想另存 Stata 图片时，使用 `graph export "fit.png", replace`。
- 如果环境中没有原命令，`browse` 和 `edit` 会把选中的前 10 行发给客户端，无法交互编辑。Windows 下的备用 `winexec` 直接启动程序并立即返回，带空格的路径要加引号。单独传入一个已有文档时可通过系统关联打开。管道等命令行语法请用 `shell`，其他平台仍通过后台 shell 启动。客户端从 Windows 系统目录启动时，服务会切换到“文档”或用户主目录。

只运行可信代码。Stata 使用本机账户权限，可以读写文件和执行外部命令。MCP 输出会交给客户端，客户端可能将结果发给模型服务商。处理敏感数据时请控制输出范围。

使用同一个 Python 执行 `python -m pip install --upgrade git+https://github.com/dyich/stata-mcp.git` 即可更新。卸载时先移除相应的客户端配置，再执行 `python -m pip uninstall stata-mcp`。

[设计记录](docs/design.md)列出了参考项目、对应问题和可选的真机测试。此项目由社区独立维护，与 StataCorp 无隶属关系。
