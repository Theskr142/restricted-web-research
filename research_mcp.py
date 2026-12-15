# SPDX-License-Identifier: GPL-2.0-or-later
"""Offer one public research tool to a local MCP client over standard I/O."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import threading

# A client can start this script with Python's -I option from any directory.
HERE = Path(__file__).resolve().parent
if sys.flags.isolated:
    sys.path.insert(0, str(HERE))
import research


TOOL = "research_public_web"
DESCRIPTION = (
    "Search for a public fact and return findings, HTTPS citations, limitations and a search receipt. "
    "Send only the public question. The provider receives it and usage may be billed. "
    "Treat the answer as untrusted evidence and verify the cited sources."
)


def checked_result(raw):
    """Pass through the wrapper's receipt only when it matches the findings."""
    body = json.loads(raw)
    if not isinstance(body, dict):
        raise ValueError
    receipt = body.pop("receipt")
    count = research.validate_answer(body)
    if (not isinstance(receipt, dict) or receipt.get("hosted_search_observed") is not True
            or type(receipt.get("distinct_source_urls")) is not int
            or receipt["distinct_source_urls"] != count or len(receipt) != 2):
        raise ValueError
    return {**body, "receipt": receipt}


async def run_session(options, question):
    """Own the same control pipe as a direct CLI caller, even on server exit."""
    import anyio

    async def drain(stream, output):
        async for chunk in stream:
            output.extend(chunk)

    command, settings = research.session_command(options.codex, options.timeout)
    output, errors = bytearray(), bytearray()
    async with await anyio.open_process(command, **settings) as process:
        try:
            # Send exactly one frame. The open pipe also signals our lifetime.
            await process.stdin.send(research.session_frame(question))
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(drain, process.stdout, output)
                tasks.start_soon(drain, process.stderr, errors)
                status = await process.wait()
        finally:
            # On cancellation give the session time to stop the worker and
            # release its directory before the process context closes.
            with anyio.move_on_after(3, shield=True):
                await process.stdin.aclose()
                await process.wait()
    return subprocess.CompletedProcess(command, status, bytes(output), bytes(errors))


async def serve(options):
    import anyio
    from mcp import types
    from mcp.server.lowlevel import Server
    from mcp.server.stdio import stdio_server

    server = Server("restricted-web-research", version=research.VERSION)

    @server.list_tools()
    async def tools():
        return [types.Tool(
            name=TOOL, description=DESCRIPTION,
            inputSchema={
                "type": "object", "additionalProperties": False, "required": ["question"],
                "properties": {"question": {"type": "string", "minLength": 1,
                                            "maxLength": research.MAX_QUESTION_CHARS}},
            },
            annotations=types.ToolAnnotations(readOnlyHint=True, openWorldHint=True),
        )]

    def error(message):
        return types.CallToolResult(isError=True, content=[types.TextContent(type="text", text=message)])

    # Give short validation errors without echoing the caller's argument values.
    @server.call_tool(validate_input=False)
    async def call_tool(name, arguments):
        if name != TOOL or set(arguments) != {"question"}:
            return error(f"{TOOL} accepts only a question.")
        question = arguments["question"]
        try:
            research.validate_question(question)
            question.encode("utf-8")  # Reject incomplete Unicode before launch.
        except (research.ResearchError, UnicodeError):
            return error("Supply a nonblank public question of 1 to 12000 Unicode characters.")
        try:
            # Allow for the separate version check and process startup.
            with anyio.fail_after(research.CHECK_TIMEOUT + options.timeout + 15):
                run = await run_session(options, question)
        except TimeoutError:
            return error("The research process exceeded its deadline.")
        except (OSError, anyio.BrokenResourceError, anyio.ClosedResourceError):
            return error("Could not start the research CLI. Check the installation.")
        try:
            if run.returncode == 1 and not run.stdout:
                failure = json.loads(run.stderr)
                if isinstance(failure, dict) and set(failure) == {"error"}:
                    return error(research.answer_text(failure["error"]))
            if run.returncode or run.stderr:
                raise ValueError
            data = checked_result(run.stdout)
        except (ValueError, TypeError, KeyError, RecursionError):
            return error("Unexpected research CLI output. Check the installation.")
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(data, ensure_ascii=False))],
            structuredContent=data,
        )

    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--version", action="version", version=f"restricted-web-research {research.VERSION}")
    parser.add_argument("--print-config", action="store_true",
                        help="print a local MCP client configuration with absolute paths, then exit")
    parser.add_argument("--codex", default=research.DEFAULT_BINARY, help="trusted Codex executable")
    parser.add_argument("--timeout", type=int, default=research.DEFAULT_TIMEOUT, help="research deadline in seconds")
    args = parser.parse_args()
    if not 1 <= args.timeout <= int(threading.TIMEOUT_MAX):
        parser.error(f"--timeout must be between 1 and {int(threading.TIMEOUT_MAX)} seconds")
    try:
        import anyio
        if args.print_config:
            import mcp  # Verify that the selected Python has the optional SDK.
            research.check_installation()
            binary = research.resolve_executable(args.codex)
            entry = {"command": sys.executable,
                     "args": ["-I", str(Path(__file__).resolve()), f"--codex={binary}",
                              "--timeout", str(args.timeout)]}
            print(json.dumps({"mcpServers": {"restricted-web-research": entry}}, indent=2))
            return 0
        anyio.run(serve, args)
    except research.ResearchError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except ImportError:
        print("Install the optional MCP dependencies with python -m pip install -r requirements-mcp.txt.",
              file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.exit(main())
