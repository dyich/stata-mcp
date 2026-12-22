"""stdio entry point. Tool discovery does not start or import Stata."""

import argparse
import asyncio
import os
import sys
from importlib.metadata import version
from pathlib import Path
from time import monotonic

import mcp_types as types
from anyio.abc import ObjectReceiveStream
from jsonschema import Draft202012Validator
from mcp import MCPError, stdio_server
from mcp.server.lowlevel.server import Server
from mcp_types.version import LATEST_MODERN_VERSION

from .sessions import RUN_WAIT, Sessions

SESSION = {
    "type": "string", "minLength": 1, "maxLength": 128,
    # Preserve existing Unicode names and internal spaces.
    "pattern": r"^(?=.*\S)[^\x00-\x1f\x7f-\x9f]+(?![\s\S])",
}
RUN = {
    "session_id": {**SESSION, "description": "Reuse this session's data. Defaults to default."},
    "timeout": {"type": "integer", "minimum": 1, "maximum": 86400, "default": RUN_WAIT,
                "description": "Seconds to wait before returning progress, including startup. "
                               "Never stops Stata or loses data."},
    "working_dir": {"type": "string", "minLength": 1,
                    "description": "Existing directory for Stata. Prefer an absolute path."},
}


def tool(name, description, properties, required=(), read_only=False):
    return types.Tool(
        name=name,
        description=description,
        annotations=types.ToolAnnotations(
            read_only_hint=read_only, destructive_hint=not read_only
        ),
        input_schema={
            "type": "object", "properties": properties,
            "required": list(required), "additionalProperties": False,
        },
    )


TOOLS = {
    spec.name: spec for spec in (
        tool(
            "stata_run_selection",
            "Execute trusted Stata code in a persistent local session. "
            "Graphs are returned as images, so export one only when the user wants a file. "
            "Stata overwrites unnamed graphs. Add name() to get several from one call. "
            "Long code returns progress. Then use stata_status and do not run it again. "
            "Nobody can type here, so avoid pause, _request() and programs that ask for input. "
            "Omit working_dir to keep Stata's current folder.",
            {"selection": {"type": "string", "minLength": 1}, **RUN},
            ["selection"],
        ),
        tool(
            "stata_run_file",
            "Run an existing .do file unchanged. Defaults to its parent directory. "
            "Resolve a relative file_path against working_dir or the server launch directory. "
            "Avoid interactive prompts. Long files return progress. "
            "Then use stata_status and do not run it again.",
            {"file_path": {"type": "string", "minLength": 1}, **RUN},
            ["file_path"],
        ),
        tool(
            "stata_session",
            "List this client's sessions, or stop or destroy one by session_id. "
            "Stop requests an interrupt and keeps session data. On Windows this may "
            "terminate the current shell command and its children. "
            "Destroy discards unsaved state. Only destroy when the user agrees.",
            {"action": {"type": "string", "enum": ["list", "stop", "destroy"], "default": "list"},
             "session_id": SESSION},
        ),
        tool(
            "stata_status",
            "Check a run without changing it. Returns the latest output while it runs, "
            "then its full result.",
            {"session_id": {**SESSION, "description": "Defaults to default."},
             "wait_seconds": {
                 "type": "integer", "minimum": 0, "maximum": 1800, "default": 0,
                 "description": "Wait up to this long for the run to end. Stay below the "
                                "client's tool timeout, 60 seconds by default in Codex."}},
            read_only=True,
        ),
    )
}


VALIDATORS = {key: Draft202012Validator(t.input_schema) for key, t in TOOLS.items()}


def argument_error(problem):
    # Don't echo a selection, file path or other input in validation errors.
    key = next(iter(problem.path), "arguments")
    rule = problem.validator
    if rule == "required":
        return problem.message
    if rule == "additionalProperties":
        return "Unexpected argument. Allowed: " + ", ".join(problem.schema["properties"])
    if rule == "pattern":
        return "Invalid session_id. Use a nonblank name without control characters."
    return f"Invalid {key}. Expected {rule} {problem.validator_value}."


# Discovery handling adapted from dyich/colab-mcp-plus, copyright 2026 Google Inc.
# Modified for Stata MCP to supply defaults only for versionless discovery.
# Licensed under Apache-2.0. See notices/colab-mcp-plus.txt.
class Requests(ObjectReceiveStream):
    """Accommodate clients whose first message is discovery without a version."""

    def __init__(self, stream):
        self.stream = stream
        self.discovery = None

    async def receive(self):
        item = await self.stream.receive()
        request = getattr(item, "message", None)
        if isinstance(request, types.JSONRPCRequest):
            params = request.params or {}
            meta = params.get("_meta", {})
            if isinstance(meta, dict):
                if self.discovery is None:
                    self.discovery = (
                        request.method in {"server/discover", "tools/list"}
                        and types.PROTOCOL_VERSION_META_KEY not in meta
                    )
                if self.discovery and request.method != "initialize":
                    defaults = {
                        types.PROTOCOL_VERSION_META_KEY: LATEST_MODERN_VERSION,
                        types.CLIENT_CAPABILITIES_META_KEY: {},
                    }
                    request.params = {**params, "_meta": {**defaults, **meta}}
        return item

    async def aclose(self):
        await self.stream.aclose()


async def serve(options):
    sessions = Sessions(options)

    async def list_tools(ctx, params):
        if params and params.cursor is not None:
            raise MCPError(code=types.INVALID_PARAMS, message="Invalid cursor")
        return types.ListToolsResult(tools=list(TOOLS.values()))

    async def call_tool(ctx, params):
        if params.name not in TOOLS:
            raise MCPError(code=types.INVALID_PARAMS, message="Unknown tool")
        args = params.arguments or {}
        problem = next(VALIDATORS[params.name].iter_errors(args), None)
        if problem:
            return types.CallToolResult(
                content=[types.TextContent(text=argument_error(problem))],
                is_error=True,
            )
        details, images = None, []
        try:
            if params.name == "stata_session":
                text, failed = await sessions.manage(args), False
            else:
                started = monotonic()
                if params.name == "stata_status":
                    result = await sessions.status(args)
                else:
                    result = await sessions.execute(args)
                text, failed = result["text"], result["error"]
                images = result.get("images", [])
                run = result.get("run")
                seconds = run.seconds if run else monotonic() - started
                # Some clients show only structuredContent when both formats exist.
                # Mirror the same bounded preview, including any Stata error.
                details = {
                    "output": text,
                    "session_id": args.get("session_id", "default"),
                    "duration_ms": round(seconds * 1000),
                    **result.get("details", {}),
                }
        except (OSError, ValueError) as exc:
            text, failed = str(exc), True
        return types.CallToolResult(
            content=[
                types.TextContent(text=text),
                *(types.ImageContent(data=data, mime_type="image/png") for data in images),
            ],
            # For the same reason, structured content would hide the images.
            structured_content=None if images else details,
            is_error=failed,
        )

    server = Server(
        "stata-mcp", version=version("stata-mcp"),
        instructions="Only run trusted Stata code. Reuse session_id for related requests. "
                     "A client restart loses the session. Never silently retry a failed do-file. "
                     "If code is still running, follow it with stata_status. "
                     "Sessions stay open until the client exits, so do not close them unasked.",
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        get_tool_input_schema=lambda key: TOOLS[key].input_schema if key in TOOLS else None,
    )
    try:
        async with stdio_server() as (reader, writer):
            await server.run(Requests(reader), writer, server.create_initialization_options())
    finally:
        await sessions.close()


def leave_system_folder():
    """Claude Desktop starts servers in C:\\Windows\\system32. Never save files there."""
    windows = os.getenv("SystemRoot")
    if windows and Path.cwd().is_relative_to(Path(windows).resolve()):
        documents = Path.home() / "Documents"
        os.chdir(documents if documents.is_dir() else Path.home())


def edition(value):
    normalized = value.strip().lower() or "mp"
    if normalized not in ("mp", "se", "be"):
        raise argparse.ArgumentTypeError("Expected mp, se or be")
    return normalized


def main():
    parser = argparse.ArgumentParser(description="Serve local Stata sessions over MCP stdio.")
    parser.add_argument(
        "--version", action="version",
        version=f"stata-mcp {version('stata-mcp')} (Python {sys.version.split()[0]} at {sys.executable})",
    )
    parser.add_argument("--stata-path", type=Path, default=os.getenv("STATA_PATH", "").strip() or None,
                        help="Stata installation directory containing utilities/pystata")
    parser.add_argument("--edition", type=edition, metavar="{mp,se,be}",
                        default=os.getenv("STATA_EDITION", "mp"))
    parser.add_argument("--max-sessions", type=int, default=4, help="Maximum workers per client")
    parser.add_argument("--max-chars", type=int, default=40000, help="Output preview length")
    parser.add_argument("--log-dir", type=Path, help="Optional folder for full UTF-8 text logs")
    options = parser.parse_args()
    if options.max_sessions < 1 or options.max_chars < 256:
        parser.error("--max-sessions must be positive and --max-chars must be at least 256")
    if options.stata_path:
        options.stata_path = options.stata_path.expanduser().resolve()
    if options.log_dir:
        options.log_dir = options.log_dir.expanduser().resolve()
        options.log_dir.mkdir(parents=True, exist_ok=True)
    leave_system_folder()
    asyncio.run(serve(options))
