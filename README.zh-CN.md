# Stata MCP

[![测试](https://github.com/dyich/stata-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/dyich/stata-mcp/actions/workflows/ci.yml) · [English](README.md) · [设计与测试](docs/design.md)

在 Codex、Claude Code 或 Antigravity 里直接运行本机 Stata。三个客户端可以共用一份安装。客户端通过标准输入输出（stdio）启动程序，首次执行代码时才加载 Stata。无需打开 VS Code、安装编辑器扩展或启动 HTTP 服务。

**当前为预览版。** GitHub Actions 在 Windows 和 Linux 上启动真实的 MCP 命令，模拟 PyStata 执行。真实 Stata 和三款客户端的桌面界面需另行验证。

## 安装

准备好 [uv](https://docs.astral.sh/uv/)、Git 和已授权的本机 Stata。确认安装目录下有 `utilities/pystata/config.py`。项目需要 Python 3.11 及以上版本，选择与本机 PyStata 兼容的版本。下面两种方式任选一种。

**直接从 GitHub 安装**

```sh
uv tool install --python 3.13 git+https://github.com/dyich/stata-mcp.git
uv tool dir --bin
```

**先拉取代码，检查后再安装**

```sh
git clone https://github.com/dyich/stata-mcp.git
cd stata-mcp
uv tool install --python 3.13 .
```

在 Windows PowerShell 中查看启动程序的实际路径和版本。

```powershell
$exe = Join-Path (uv tool dir --bin) 'stata-mcp.exe'
$exe
& $exe --version
```

macOS 和 Linux 可用 `command -v stata-mcp` 查看命令路径。平时由客户端自动启动。直接双击程序或在终端运行不带参数的命令时，它会等待 MCP 请求。

## 配置

下文用虚拟用户名和 Stata/MP 举例。把 `command` 改为刚刚查到的路径，把 `--stata-path` 后面的值改为包含 `utilities` 的 Stata 安装目录。按实际版本填写 `mp`、`se` 或 `be`。也可以在客户端环境中设置 `STATA_PATH` 和 `STATA_EDITION`，命令行参数优先。

已有同名 HTTP 服务时，先保存原配置，再替换该客户端的 `stata-mcp` 条目，移除旧的 URL 和代理参数。保留其他 MCP 服务。保存后重启客户端。建议先迁移一个客户端，验证通过后再迁移其余客户端。

### Codex

在 [Codex](https://developers.openai.com/codex/mcp/) 中添加本地 stdio 服务，或修改 `~/.codex/config.toml` 中对应的配置。每个服务器名只保留一段。

```toml
[mcp_servers.stata-mcp]
command = 'C:/Users/alex/.local/bin/stata-mcp.exe'
args = ['--stata-path', 'C:/Program Files/Stata18', '--edition', 'mp']
```

### Claude Code

[Claude Code](https://code.claude.com/docs/en/mcp) 用户可用 `claude mcp get stata-mcp` 查看已有条目的作用范围。已有同名服务时，按下方 JSON 更新原条目。仅在首次添加时运行以下命令。

```sh
claude mcp add --transport stdio --scope user stata-mcp -- "C:/Users/alex/.local/bin/stata-mcp.exe" --stata-path "C:/Program Files/Stata18" --edition mp
```

### Antigravity 和其他 JSON 客户端

在 [Antigravity](https://antigravity.google/docs/mcp/) 的 MCP 配置页打开当前配置文件。若已有 `mcpServers`，只合并其中的 `stata-mcp`。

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

## 检查连接

可以把下面这段话交给客户端。

> 用 stata_run_selection 在名为 demo 的新会话中运行 `scalar answer = 6 * 7`。用相同的 session_id 再单独运行 `display answer`。把输出给我看，最后用 stata_session 销毁 demo 会话。

第二次调用应返回 `42`。工具能列出只说明 MCP 已启动，执行成功才能确认 Stata 路径、版本和授权可用。

| 工具 | 主要参数 | 功能 |
| --- | --- | --- |
| `stata_run_selection` | `selection` | 用 `include` 执行 UTF-8 代码片段。默认沿用会话当前目录。 |
| `stata_run_file` | `file_path` | 用 `do` 执行原始文件。默认切换到该文件所在目录。 |
| `stata_session` | `action`、`session_id` | `list` 查看状态，`destroy` 结束指定会话并释放内存。 |

前两个工具还支持 `working_dir`、`session_id` 和 `timeout`。推荐提供绝对路径。相对文件名从指定的 `working_dir` 解析，省略时从 MCP 启动目录解析。Stata 目录切换会延续到该会话的下次调用。路径可以带中文和空格，不能含双引号、换行、美元符号或反引号。

## 会话、日志和图形

- 默认会话名是 `default`。同一个服务进程内，指定相同会话名可以继续使用内存里的数据和全局宏。不同客户端各自启动进程，即使会话名相同，也不会共享内存。会话间仍能读写同一磁盘文件。
- 同一会话正在执行时，新请求会收到忙碌提示。需要并行时换一个会话名。每个进程默认最多 4 个会话，可用 `--max-sessions` 调整。会话会保留到手动销毁或服务退出。
- 默认超时 600 秒，包含首次加载时间。长任务可以设置更长的 `timeout`，客户端自身也可能有超时限制。超时、取消或执行进程崩溃会丢失该会话未保存的内存状态。程序不会自动重跑。重试前请检查已经写出的文件。
- 长输出默认保留首尾约 40,000 个字符，可用 `--max-chars` 调整。默认只做临时捕获，正常完成后清理。若要保留完整文本，配置 `--log-dir`。程序不会主动关闭你的 Stata 日志。
- 需要保存图形时，在脚本中明确写出 `graph export "fit.png", replace` 等命令。程序会保留脚本原本的作图和命名行为。

只运行可信代码。Stata 使用本机账户权限，可以读写文件和执行外部命令。MCP 输出会交给客户端，客户端可能将结果发给模型服务商。处理敏感数据时请控制输出范围。

从 Git 安装的版本可用 `uv tool upgrade stata-mcp` 更新。卸载时先移除相应的客户端配置，再执行 `uv tool uninstall stata-mcp`。

[设计记录](docs/design.md)列出了参考项目、对应问题和可选的真机测试。此项目由社区独立维护，与 StataCorp 无隶属关系。
