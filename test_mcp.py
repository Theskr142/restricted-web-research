# SPDX-License-Identifier: GPL-2.0-or-later
"""Use a real optional MCP client and a temporary stand-in for the research CLI."""
import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import timedelta
from hashlib import sha256
from importlib.util import find_spec
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HAS_SDK = find_spec("mcp") is not None
if HAS_SDK:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client


TOOL = "research_public_web"
READ_TOOL = "read_public_page"
FAKE_PAGE_FETCH = '''
def fetch(url):
    from pathlib import Path
    root = Path(__file__).parent
    (root / "requested").write_text(url, encoding="utf-8")
    return url, 0, "text/html", "utf-8", (root / "sample.html").read_bytes()

if __name__ == "__main__":
    sys.exit(main())
'''

FAKE_MAIN = '''
def research(question, binary, timeout, *, lifetime=None):
    root = Path(__file__).parent
    assert binary == str(root / "No worker.exe") and timeout == 37
    assert lifetime is not None
    if question == "wait":
        with (root / "held").open("w") as held:
            if sys.platform != "win32":
                import fcntl
                fcntl.flock(held, fcntl.LOCK_EX)
            (root / "started").touch()
            deadline = time.monotonic() + 15
            while not lifetime.closed and time.monotonic() < deadline:
                time.sleep(0.02)
        if lifetime.closed:
            (root / "closed").touch()
        raise ResearchError("Stopped")
    if question == "error":
        raise ResearchError("Fixture failure")
    count = 2 if question == "bad receipt" else 1
    return {"findings": [{"fact": question, "source_url": "https://example.org/"}],
            "limitations": [],
            "receipt": {"hosted_search_observed": True, "distinct_source_urls": count}}

if __name__ == "__main__":
    sys.exit(main())
'''


@unittest.skipUnless(HAS_SDK, "Optional MCP SDK is not installed")
class McpTests(unittest.IsolatedAsyncioTestCase):
    @asynccontextmanager
    async def anonymous_client(self, *, reader=False):
        from test_mwmbl import install_fixture

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            package = root / "Search 雪"
            package.mkdir()
            install_fixture(package)
            script = package / "research_mcp.py"
            flags = ["--provider", "mwmbl"]
            if reader:
                flags.append("--enable-page-read")
                source = Path(__file__).with_name("page_reader.py").read_text(encoding="utf-8")
                definitions, marker, _ = source.partition('if __name__ == "__main__":')
                self.assertTrue(marker)
                self.assertIn("def fetch(", definitions)
                (package / "page_reader.py").write_text(definitions + FAKE_PAGE_FETCH, encoding="utf-8")
            empty = root / "empty"
            empty.mkdir()
            env = {"PATH": str(empty), "CODEX_HOME": str(empty), "RESEARCH_FIXTURE_MARKER": "test"}
            run = await asyncio.to_thread(
                subprocess.run, [sys.executable, "-I", str(script), *flags, "--print-config"],
                cwd=root, env=dict(os.environ, **env), capture_output=True, timeout=20, stdin=subprocess.DEVNULL)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(run.stderr, b"")
            entry = json.loads(run.stdout)["mcpServers"]["restricted-web-research"]
            if reader:
                self.assertIn("--enable-page-read", entry["args"])
            else:
                self.assertEqual(entry, {"command": sys.executable,
                                  "args": ["-I", str(script), "--provider", "mwmbl", "--timeout", "30"]})
            params = StdioServerParameters(**entry, cwd=root, env=env)
            async with stdio_client(params) as streams:
                async with ClientSession(*streams, read_timeout_seconds=timedelta(seconds=25)) as session:
                    await session.initialize()
                    yield session, package
            self.assertEqual(list(empty.iterdir()), [])

    async def test_anonymous_config_can_be_used_with_no_codex_installation(self):
        async with self.anonymous_client() as (session, _):
            tools = (await session.list_tools()).tools
            self.assertEqual([tool.name for tool in tools], [TOOL])
            self.assertIn("Mwmbl", tools[0].description)
            self.assertEqual(tools[0].inputSchema["properties"]["question"]["maxLength"], 512)
            for args in ({"question": "q" * 513}, {"question": "q", "provider": "codex"},
                         {"question": "q", "url": "https://example.org/"}, {"question": "  "}):
                self.assertTrue((await session.call_tool(TOOL, args)).isError)
            failure = await session.call_tool(TOOL, {"question": "busy"})
            self.assertTrue(failure.isError)
            self.assertIn("limit", failure.content[0].text)
            start = time.monotonic()
            queries = ["First 雪", "Second 🌍"]
            replies = await asyncio.gather(*(session.call_tool(TOOL, {"question": q}) for q in queries))
            self.assertGreaterEqual(time.monotonic() - start, 0.9)
            for query, reply in zip(queries, replies):
                self.assertFalse(reply.isError, reply.content)
                result = reply.structuredContent
                self.assertEqual(json.loads(reply.content[0].text), result)
                self.assertEqual(result["results"][0]["title"], query)
                self.assertEqual(result["receipt"]["provider"], "mwmbl")
                self.assertFalse(result["receipt"]["hosted_search_observed"])
                self.assertEqual(result["receipt"]["distinct_source_urls"], 1)

    async def test_opt_in_reader_requires_a_search_result_and_paginates_unicode(self):
        async with self.anonymous_client(reader=True) as (session, package):
            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            self.assertEqual(set(tools), {TOOL, READ_TOOL})
            schema = tools[READ_TOOL].inputSchema
            self.assertEqual(schema["required"], ["url"])
            self.assertEqual(set(schema["properties"]), {"url", "offset"})
            self.assertEqual(schema["properties"]["url"]["type"], "string")
            self.assertEqual(schema["properties"]["offset"]["type"], "integer")

            url = "https://example.org/"
            text = "雪" * 15999 + "🌍é tail"
            html = f"<html><head><title>Test page</title></head><body><p>{text}</p></body></html>"
            (package / "sample.html").write_bytes(html.encode("utf-8"))
            self.assertTrue((await session.call_tool(READ_TOOL, {"url": url})).isError)
            search = await session.call_tool(TOOL, {"question": "example"})
            self.assertFalse(search.isError, search.content)
            self.assertEqual(search.structuredContent["results"][0]["source_url"], url)
            for args in ({}, {"url": url + "other"}, {"url": url, "offset": -1},
                         {"url": url, "offset": True}, {"url": url, "offset": "1"}, {"url": url, "limit": 1}):
                failure = await session.call_tool(READ_TOOL, args)
                self.assertTrue(failure.isError, args)
                self.assertIsNone(failure.structuredContent)
            self.assertFalse((package / "requested").exists())

            # A valid integer can still be beyond the fetched document. A
            # failed read must leave the session usable for the correct offset.
            outside = await session.call_tool(READ_TOOL, {"url": url, "offset": len(text)})
            self.assertTrue(outside.isError)
            self.assertIsNone(outside.structuredContent)
            for offset, next_offset in ((0, 16000), (16000, None)):
                args = {"url": url} if not offset else {"url": url, "offset": offset}
                reply = await session.call_tool(READ_TOOL, args)
                self.assertFalse(reply.isError, reply.content)
                result = reply.structuredContent
                self.assertEqual(json.loads(reply.content[0].text), result)
                self.assertEqual((package / "requested").read_text(encoding="utf-8"), url)
                page = result["page"]
                self.assertEqual((page["source_url"], page["title"]), (url, "Test page"))
                self.assertEqual((page["offset"], page["next_offset"]), (offset, next_offset))
                self.assertEqual(page["text"], text[offset:next_offset])
                self.assertEqual(page["total_characters"], len(text))
                self.assertEqual(page["text_sha256"], sha256(text.encode("utf-8")).hexdigest())
                self.assertTrue(result["limitations"])
                self.assertEqual(result["receipt"], {"page_read_observed": True, "requested_url": url,
                                                      "characters_returned": len(page["text"])})

    def test_generated_settings_use_absolute_paths_without_launching_a_worker(self):
        server = Path(__file__).resolve().with_name("research_mcp.py")
        with tempfile.TemporaryDirectory() as tmp:
            worker = Path(tmp).resolve() / "Test worker 雪.exe"
            worker.touch()
            worker.chmod(0o700)
            run = subprocess.run([sys.executable, "-I", str(server), "--print-config",
                                  "--codex", "./" + worker.name, "--timeout", "45"],
                                 env=dict(os.environ, PATH=tmp), cwd=tmp, timeout=20,
                                 capture_output=True, stdin=subprocess.DEVNULL)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(run.stderr, b"")
            self.assertEqual(json.loads(run.stdout), {"mcpServers": {"restricted-web-research": {
                "command": sys.executable,
                "args": ["-I", str(server), f"--codex={worker}", "--timeout", "45"],
            }}})

    def make_server(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        source = Path(__file__).resolve().parent
        server = root / "Tool 雪" / "research_mcp.py"
        server.parent.mkdir()
        shutil.copyfile(source / server.name, server)
        # Keep the real CLI and lifetime watcher. Replace only the research call.
        cli = (source / "research.py").read_text(encoding="utf-8")
        definitions, marker, _ = cli.partition('if __name__ == "__main__":')
        self.assertTrue(marker)
        (server.parent / "research.py").write_text(definitions + FAKE_MAIN, encoding="utf-8")
        return server

    @asynccontextmanager
    async def client(self):
        server = self.make_server()
        root = server.parent.parent
        params = StdioServerParameters(
            command=sys.executable,
            args=["-I", "-B", str(server), "--codex", str(server.parent / "No worker.exe"), "--timeout", "37"],
            cwd=root, env={"PATH": str(root)})
        with (root / "stderr").open("w+", encoding="utf-8", errors="replace") as errors:
            async with stdio_client(params, errlog=errors) as streams:
                async with ClientSession(*streams, read_timeout_seconds=timedelta(seconds=20)) as session:
                    try:
                        await session.initialize()
                    except Exception as exc:
                        errors.seek(0)
                        raise AssertionError(f"MCP initialization failed. {errors.read()}") from exc
                    yield session, server.parent

    async def test_discovery_input_errors_and_recovery(self):
        async with self.client() as (session, _):
            tools = (await session.list_tools()).tools
            self.assertEqual([tool.name for tool in tools], [TOOL])
            schema = tools[0].inputSchema
            self.assertEqual(set(schema["properties"]), {"question"})
            self.assertEqual(schema["properties"]["question"]["type"], "string")
            self.assertEqual(schema["required"], ["question"])
            self.assertFalse(schema["additionalProperties"])
            for arguments in ({}, {"question": 1}, {"question": "  "}, {"question": "x" * 12001},
                              {"question": "Q", "timeout": 1}, {"question": "bad receipt"}):
                reply = await session.call_tool(TOOL, arguments)
                self.assertTrue(reply.isError)
                self.assertIsNone(reply.structuredContent)
            failure = await session.call_tool(TOOL, {"question": "error"})
            self.assertTrue(failure.isError)
            self.assertEqual(failure.content[0].text, "Fixture failure")
            question = "é🌍\n雪\r\n".rjust(12000, "🌍")
            reply = await session.call_tool(TOOL, {"question": question})
            self.assertFalse(reply.isError, reply.content)
            self.assertEqual(len(reply.content), 1)
            self.assertEqual(reply.content[0].type, "text")
            self.assertEqual(json.loads(reply.content[0].text), reply.structuredContent)
            self.assertEqual(reply.structuredContent, {
                "findings": [{"fact": question, "source_url": "https://example.org/"}],
                "limitations": [],
                "receipt": {"hosted_search_observed": True, "distinct_source_urls": 1},
            })

    async def test_parallel_questions_keep_separate_answers(self):
        async with self.client() as (session, _):
            questions = ["First\n", "\ufeffSecond\r", "Third 雪"]
            replies = await asyncio.gather(*(
                session.call_tool(TOOL, {"question": question}) for question in questions))
            for question, reply in zip(questions, replies):
                self.assertFalse(reply.isError, reply.content)
                self.assertEqual(reply.structuredContent["findings"][0]["fact"], question)

    def test_forced_server_exit_closes_session_control_pipe(self):
        server = self.make_server()
        root = server.parent
        # Start the real server-side process owner and stop it without running
        # Python cleanup. Its session must detect EOF on the control pipe.
        launcher = (
            "import anyio, sys, types; sys.path.insert(0, sys.argv[1]); import research_mcp; "
            "options = types.SimpleNamespace(provider='codex', codex=sys.argv[2], timeout=37); "
            "anyio.run(research_mcp.run_session, options, 'wait')"
        )
        # Use the test runner's directory. On Windows a child keeps its current
        # directory locked until Python finishes shutting down.
        with subprocess.Popen([sys.executable, "-I", "-c", launcher, str(root), str(root / "No worker.exe")],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL) as owner:
            try:
                deadline = time.monotonic() + 10
                while not (root / "started").exists() and owner.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue((root / "started").exists())
            finally:
                owner.kill()
                owner.wait(timeout=5)
        deadline = time.monotonic() + 5
        while not (root / "closed").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue((root / "closed").exists())

    async def test_client_disconnect_releases_active_child(self):
        async with self.client() as (session, root):
            request = asyncio.create_task(session.call_tool(TOOL, {"question": "wait"}))
            try:
                started = root / "started"
                for _ in range(100):
                    if started.is_file() or request.done():
                        break
                    await asyncio.sleep(0.05)
                self.assertTrue(started.is_file())
            finally:
                request.cancel()
                with suppress(asyncio.CancelledError):
                    await request
        # Windows prevents removal of an open file. On POSIX use an advisory lock.
        path = root / "held"
        for _ in range(60):
            if not (root / "closed").exists():
                await asyncio.sleep(0.05)
                continue
            try:
                if sys.platform == "win32":
                    path.unlink()
                else:
                    import fcntl
                    with path.open("r+") as handle:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except (PermissionError, BlockingIOError):
                await asyncio.sleep(0.05)
        self.fail("The CLI outlived the disconnected MCP client")
