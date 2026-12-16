# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline coverage of the optional browser through the MCP stdio server."""
import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from hashlib import sha256
from importlib.util import find_spec
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import research_mcp


HAS_SDK = find_spec("mcp") is not None
if HAS_SDK:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client


URL = "https://example.org/"
TOOL = "browse_public_page"
PNG = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lE"
       "QVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")


class BrowserSourcesTests(unittest.TestCase):
    def test_expiry_capacity_and_independent_servers(self):
        history = research_mcp.BrowserSources()
        rows = [{"source_url": URL + str(i)} for i in range(257)]
        history.remember(rows, 0)
        self.assertIsNone(history.lookup(URL + "0", 0))
        self.assertIsNotNone(history.lookup(URL + "1", 0))
        self.assertIsNone(research_mcp.BrowserSources().lookup(URL + "1", 0))
        history.remember([rows[1]], 10)
        self.assertIsNone(history.lookup(URL + "256", 600))
        self.assertIsNotNone(history.lookup(URL + "1", 609))
        self.assertIsNone(history.lookup(URL + "1", 610))

    def test_only_same_site_links_and_four_steps_from_a_search(self):
        history = research_mcp.BrowserSources()
        history.remember([{"source_url": URL}], 0)
        root = history.lookup(URL, 0)
        links = ["https://www.example.org/first", "https://other.example.org/", "https://example.com/", URL]
        history.remember([{"url": link} for link in links], 1, root)
        self.assertIsNone(history.lookup(links[1], 1))
        self.assertIsNone(history.lookup(links[2], 1))
        self.assertEqual(history.lookup(URL, 2), root)
        parent = history.lookup(links[0], 1)
        for depth in range(2, 6):
            self.assertIsNotNone(parent)
            target = URL + str(depth)
            history.remember([{"url": target}], depth, parent)
            parent = history.lookup(target, depth)
        self.assertIsNone(parent)
        self.assertIsNone(history.lookup(URL, 600))
        self.assertIsNotNone(history.lookup(links[0], 600))
        self.assertIsNone(history.lookup(links[0], 601))

    def test_snapshot_key_and_fixed_lifetime(self):
        settings = research_mcp.browser_request({"url": URL}).browser_options
        snapshot = research_mcp.BrowserSnapshot(120, settings, {"receipt": {"requested_url": URL}})
        self.assertTrue(snapshot.matches(URL, dict(settings), 119.9))
        self.assertFalse(snapshot.matches(URL, settings, 120))
        self.assertFalse(snapshot.matches(URL + "#section", settings, 10))
        for key, change in (("scroll", 1), ("pdf_page", 2), ("expand", True), ("screenshot", True),
                            ("reveal", ["Description"]), ("focus", "Snow"), ("wait", 1)):
            self.assertFalse(snapshot.matches(URL, {**settings, key: change}, 10), key)
        defaults = research_mcp.browser_request({"url": URL, "reveal": [], "focus": "", "wait": 0})
        self.assertTrue(snapshot.matches(URL, defaults.browser_options, 11))

    def test_only_a_unique_label_from_the_current_sequence_can_be_appended(self):
        view = research_mcp.BrowserControls(120, URL, ("Details",), ("More 雪", "Next", "NEXT"))
        self.assertEqual(view.resolve(URL, ["DETAILS"], 119), ["Details"])
        self.assertEqual(view.resolve(URL, ["Details", "more 雪"], 119), ["Details", "More 雪"])
        for url, steps, now in ((URL+"next", ["Details", "More 雪"], 5),
                                (URL, ["More 雪"], 5), (URL, ["Details", "Next"], 5),
                                (URL, ["Details", "More 雪", "More 雪"], 5), (URL, ["Details"], 120)):
            with self.subTest(url=url, steps=steps, now=now), self.assertRaises(research_mcp.research.ResearchError):
                view.resolve(url, steps, now)

    def test_browser_controls_do_not_retain_page_content(self):
        document = {"page": {"text": "Large page", "controls": [{"kind": "more", "label": "Show more"}],
                             "applied": ["Read article"]}, "receipt": {"requested_url": URL}, "image": PNG}
        choices = research_mcp.BrowserControls.from_result(document, 90)
        self.assertEqual(choices, (90, URL, ("Read article",), ("Show more",)))
        document["page"] = {"text": "PDF"}
        self.assertIsNone(research_mcp.BrowserControls.from_result(document, 120))

    def test_full_size_unicode_parts_preserve_the_validated_original(self):
        body = "🌍雪" * 256000
        page = {"text": body, "offset": 0, "next_offset": None, "total_characters": len(body),
                "text_sha256": sha256(body.encode()).hexdigest()}
        original = {"page": page, "limitations": ["Synthetic."], "image": PNG}
        snapshot = research_mcp.BrowserSnapshot(120, {}, original)
        parts = []
        offset = 0
        while offset is not None:
            data = snapshot.part(offset)
            self.assertEqual(data.pop("image"), PNG)
            self.assertEqual(len(data["limitations"]), 2)
            self.assertEqual(data["page"]["offset"], offset)
            self.assertEqual(data["page"]["text_sha256"], page["text_sha256"])
            parts.append(data["page"]["text"])
            offset = data["page"]["next_offset"]
        self.assertEqual(len(parts), 32)
        self.assertEqual("".join(parts), body)
        self.assertIsNone(page["next_offset"])
        self.assertEqual(original["image"], PNG)
        self.assertEqual(original["limitations"], ["Synthetic."])


# Preserve the CLI parser, session lifetime pipe and output validator. Replace
# only browser installation and rendering in the temporary package.
FAKE_BROWSER = '''
from hashlib import sha256

root = Path(__file__).parent
original_check = check_installation

def check_installation(provider="codex"):
    if provider == "browser":
        (root / "checked").touch()
    else:
        original_check(provider)

def browse_page(url, timeout, offset, browser_options, *, lifetime=None, offline=False, all_text=False):
    assert lifetime is not None and timeout == 120 and not offline
    assert all_text == (offset == 0)
    with (root / "calls").open("a", encoding="utf-8") as log:
        print(json.dumps([url, offset, browser_options]), file=log)
    if (root / "pause").exists():
        (root / "started").touch()
        until = time.monotonic() + 12
        while not lifetime.closed and time.monotonic() < until:
            time.sleep(0.02)
        if lifetime.closed:
            (root / "stopped").touch()
        raise ResearchError("Stopped synthetic browser")
    if url.endswith("/next"):
        # Concurrent requests must not launch overlapping browser workers.
        with (root / "active").open("x"):
            time.sleep(0.15)
        (root / "active").unlink()
    body = "雪" * 16000 + ("☀" if (root / "revised").exists() else "🌍")
    if (root / "short").exists():
        body = "Short article"
    end = len(body) if all_text else offset + 16000
    target = "https://example.org/" + ("unconfirmed" if url.endswith("/bad") else "next")
    links = [{"label": "Continue", "url": target}, {"label": "Broken", "url": "https://example.org/bad"},
             {"label": "PDF", "url": "https://example.org/book.pdf"}]
    page = {"source_url": url, "title": "Example", "content_type": "text/html",
            "text": body[offset:end], "text_sha256": sha256(body.encode()).hexdigest(),
            "offset": offset, "next_offset": end if end < len(body) else None,
            "total_characters": len(body), "links": links, "expanded": 0, "scroll_y": 0,
            "document_height": 800, "viewport_height": 800, "page_number": None, "page_count": None}
    receipt = {"browser_render_observed": not url.endswith("/bad"), "requested_url": url,
               "requests": 1, "bytes_received": 50000, "blocked_resources": 0, "redirect_count": 0,
               "engine": "chromium"}
    if url == "https://example.org/":
        page["source_url"] = "https://www.example.org/home"
        receipt.update(requests=2, redirect_count=1)
    if url.endswith(".pdf"):
        page.update(content_type="application/pdf", page_number=browser_options["pdf_page"],
                    page_count=10000, links=[])
        receipt["engine"] = "poppler"
    elif (root / "interactive").exists():
        revealed = browser_options.get("reveal", [])
        controls = [{"kind": "more", "label": "Load more"}]
        if not revealed:
            controls.append({"kind": "tab", "label": "Specifications 雪"})
        else:
            controls.append({"kind": "section", "label": "Measurements"})
        page.update(controls=controls, applied=revealed, focused=bool(browser_options.get("focus")))
    if (root / "corrupt").exists():
        page["text_sha256"] = "0" * 64
    return {"page": page, "receipt": receipt, "limitations": ["Synthetic page."],
            "image": PNG if browser_options["screenshot"] else None}

'''


@unittest.skipUnless(HAS_SDK, "Optional MCP SDK is not installed")
class BrowserMcpTests(unittest.IsolatedAsyncioTestCase):
    @asynccontextmanager
    async def client(self, *, reader=False, overrides=""):
        from test_mwmbl import install_fixture

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            package = root / "Tool 雪"
            package.mkdir()
            install_fixture(package)
            cli = package / "research.py"
            definitions, marker, main = cli.read_text(encoding="utf-8").partition('if __name__ == "__main__":')
            self.assertTrue(marker)
            self.assertIn("def browse_page(", definitions)
            cli.write_text(definitions + f"PNG = {PNG!r}\n" + FAKE_BROWSER + marker + main, encoding="utf-8")
            flags = ["--provider", "mwmbl", "--enable-browser"]
            if reader:
                (package / "page_reader.py").write_text('raise SystemExit("Unexpected read")', encoding="utf-8")
                flags.append("--enable-page-read")
            server = package / "research_mcp.py"
            if overrides:
                definitions, marker, main = server.read_text(encoding="utf-8").partition('if __name__ == "__main__":')
                self.assertTrue(marker)
                server.write_text(definitions + overrides + "\n" + marker + main, encoding="utf-8")
            env = {"PATH": str(root), "CODEX_HOME": str(root)}
            run = await asyncio.to_thread(
                subprocess.run, [sys.executable, "-I", str(server), *flags, "--print-config"],
                cwd=root, env=dict(os.environ, **env), capture_output=True, timeout=25, stdin=subprocess.DEVNULL)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(run.stderr, b"")
            entry = json.loads(run.stdout)["mcpServers"]["restricted-web-research"]
            self.assertIn("--enable-browser", entry["args"])
            self.assertEqual("--enable-page-read" in entry["args"], reader)
            (package / "checked").unlink()
            params = StdioServerParameters(**entry, cwd=root, env=env)
            async with stdio_client(params) as streams:
                async with ClientSession(*streams, read_timeout_seconds=timedelta(seconds=25)) as session:
                    await session.initialize()
                    self.assertTrue((package / "checked").is_file())
                    yield session, package

    async def test_discovery_strict_options_and_recovery(self):
        async with self.client() as (session, package):
            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            self.assertEqual(set(tools), {"research_public_web", TOOL})
            schema = tools[TOOL].inputSchema
            self.assertEqual(schema["required"], ["url"])
            self.assertFalse(schema["additionalProperties"])
            self.assertEqual(set(schema["properties"]), {"url", "offset", "scroll", "pdf_page", "expand",
                                                        "screenshot", "wait", "reveal", "focus"})
            self.assertEqual(schema["properties"]["reveal"]["maxItems"], 4)
            self.assertEqual(schema["properties"]["reveal"]["items"]["maxLength"], 120)
            self.assertEqual(schema["properties"]["wait"]["maximum"], 20)
            self.assertEqual(schema["properties"]["focus"]["maxLength"], 160)
            self.assertTrue((await session.call_tool(TOOL, {"url": URL})).isError)
            search = await session.call_tool("research_public_web", {"question": "example"})
            self.assertFalse(search.isError, search.content)
            for args in ({}, {"url": 42}, {"url": URL + "other"}, {"url": URL, "extra": 1}):
                self.assertTrue((await session.call_tool(TOOL, args)).isError, args)
            for field, values in (("offset", [-1, True, 512000]), ("scroll", [False, -1, 13, 1.5]),
                                  ("pdf_page", [0, 10001, True, "1"]), ("expand", [1, None]),
                                  ("screenshot", [0, "false"]), ("wait", [-1, 21, True, "1", 1.5]),
                                  ("focus", [None, 0, [], "x" * 161, "a\nb", "  "]),
                                  ("reveal", [None, "Details", {}, ["x"] * 5, [1], ["x" * 121],
                                              [""], [" Leading"], ["Tab\tName"]])):
                for value in values:
                    reply = await session.call_tool(TOOL, {"url": URL, field: value})
                    self.assertTrue(reply.isError, (field, value))
                    self.assertIsNone(reply.structuredContent)
            for args in ({"focus": "a", "scroll": 1}, {"wait": 2, "pdf_page": 2},
                         {"focus": "a", "pdf_page": 2}, {"pdf_page": 3, "expand": True}):
                self.assertTrue((await session.call_tool(TOOL, {"url": URL, **args})).isError, args)
            self.assertFalse((package / "calls").exists())
            reply = await session.call_tool(TOOL, {"url": URL})
            self.assertFalse(reply.isError, reply.content)
            self.assertEqual(len(reply.content), 1)
            self.assertEqual(json.loads(reply.content[0].text), reply.structuredContent)
            self.assertNotIn("image", reply.structuredContent)
            self.assertEqual(json.loads((package / "calls").read_text(encoding="utf-8")),
                             [URL, 0, {"screenshot": False, "expand": False, "scroll": 0, "pdf_page": 1}])

    async def test_discover_reveal_focus_and_page_through_the_same_view(self):
        async with self.client() as (session, package):
            (package / "interactive").touch()
            await session.call_tool("research_public_web", {"question": "example"})
            initial = await session.call_tool(TOOL, {"url": URL})
            self.assertFalse(initial.isError, initial.content)
            page = initial.structuredContent["page"]
            self.assertEqual(page["applied"], [])
            self.assertFalse(page["focused"])
            label = page["controls"][1]["label"]
            self.assertEqual(label, "Specifications 雪")
            view = {"url": URL, "reveal": [label.lower()], "wait": 8, "focus": "雪", "screenshot": True}
            result = await session.call_tool(TOOL, view)
            self.assertFalse(result.isError, result.content)
            page = result.structuredContent["page"]
            self.assertTrue(page["focused"])
            self.assertEqual(page["applied"], [label])
            self.assertEqual(result.content[1].data, PNG)
            tail = await session.call_tool(TOOL, {**view, "reveal": [label], "offset": page["next_offset"]})
            self.assertFalse(tail.isError, tail.content)
            self.assertEqual(tail.structuredContent["page"]["text"], "🌍")
            self.assertIn("No new requests", tail.structuredContent["limitations"][-1])
            calls = [json.loads(line) for line in (package / "calls").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[-1][2]["reveal"], [label])
            self.assertEqual(calls[-1][2]["wait"], 8)
            self.assertEqual(calls[-1][2]["focus"], "雪")
            for count in range(1, 4):
                sequence = [label] + ["Load more"] * count
                result = await session.call_tool(TOOL, {"url": URL, "reveal": sequence})
                self.assertFalse(result.isError, result.content)
                self.assertEqual(result.structuredContent["page"]["applied"], sequence)
            extra = await session.call_tool(TOOL, {"url": URL, "reveal": [label] + ["Load more"] * 4})
            self.assertTrue(extra.isError)
            self.assertEqual(len((package / "calls").read_text(encoding="utf-8").splitlines()), 5)

    async def test_unoffered_wrong_page_and_stale_choices_do_not_start_a_worker(self):
        async with self.client() as (session, package):
            (package / "interactive").touch()
            (package / "short").touch()
            await session.call_tool("research_public_web", {"question": "example"})
            view = {"url": URL, "reveal": ["Load more"]}
            first = await session.call_tool(TOOL, view)
            self.assertTrue(first.isError)
            self.assertIn("page.controls", first.content[0].text)
            self.assertFalse((package / "calls").exists())
            await session.call_tool(TOOL, {"url": URL})
            for bad in ({**view, "reveal": ["Measurements"]}, {**view, "url": URL+"next"},
                        {**view, "reveal": ["Load more", "Load more"]}):
                reply = await session.call_tool(TOOL, bad)
                self.assertTrue(reply.isError, bad)
                self.assertIsNone(reply.structuredContent)
            self.assertFalse((await session.call_tool(TOOL, view)).isError)
            self.assertTrue((await session.call_tool(TOOL, {"url": URL, "reveal": ["Specifications 雪"]})).isError)
            await session.call_tool(TOOL, {"url": URL+"next"})
            self.assertTrue((await session.call_tool(TOOL, view)).isError)
            self.assertEqual(len((package / "calls").read_text(encoding="utf-8").splitlines()), 3)

    async def test_expiry_and_failed_refresh_clear_controls_even_on_short_pages(self):
        async with self.client(overrides="SNAPSHOT_SECONDS = 0.03") as (session, package):
            (package / "interactive").touch()
            (package / "short").touch()
            await session.call_tool("research_public_web", {"question": "example"})
            result = await session.call_tool(TOOL, {"url": URL})
            self.assertFalse(result.isError, result.content)
            await asyncio.sleep(0.08)
            expired = await session.call_tool(TOOL, {"url": URL, "reveal": ["Load more"]})
            self.assertTrue(expired.isError)
            self.assertEqual(len((package / "calls").read_text(encoding="utf-8").splitlines()), 1)
        async with self.client() as (session, package):
            (package / "interactive").touch()
            (package / "short").touch()
            await session.call_tool("research_public_web", {"question": "example"})
            await session.call_tool(TOOL, {"url": URL})
            (package / "corrupt").touch()
            self.assertTrue((await session.call_tool(TOOL, {"url": URL})).isError)
            (package / "corrupt").unlink()
            stale = await session.call_tool(TOOL, {"url": URL, "reveal": ["Load more"]})
            self.assertTrue(stale.isError)
            self.assertEqual(len((package / "calls").read_text(encoding="utf-8").splitlines()), 2)

    async def test_canceled_reveal_closes_session_and_discards_view_and_controls(self):
        from mcp import McpError, types

        async def wait_for_file(path):
            while not path.exists():
                await asyncio.sleep(0.02)

        async with self.client() as (session, package):
            (package / "interactive").touch()
            await session.call_tool("research_public_web", {"question": "example"})
            first = await session.call_tool(TOOL, {"url": URL})
            self.assertFalse(first.isError, first.content)
            (package / "pause").touch()
            view = {"url": URL, "reveal": ["Load more"]}
            # The pinned SDK assigns this ID in send_request, before waiting
            # for the tool response. Cancel through the actual stdio protocol.
            request_id = session._request_id
            pending = asyncio.create_task(session.call_tool(TOOL, view))
            try:
                await asyncio.wait_for(wait_for_file(package / "started"), timeout=10)
                cancel = types.CancelledNotification(params=types.CancelledNotificationParams(requestId=request_id))
                await session.send_notification(types.ClientNotification(root=cancel))
                with self.assertRaisesRegex(McpError, "cancelled"):
                    await asyncio.wait_for(pending, timeout=10)
                await asyncio.wait_for(wait_for_file(package / "stopped"), timeout=6)
            finally:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
            (package / "pause").unlink()
            self.assertTrue((await session.call_tool(TOOL, view)).isError)
            tail = await session.call_tool(TOOL, {"url": URL, "offset": 16000})
            self.assertFalse(tail.isError, tail.content)
            self.assertEqual(len((package / "calls").read_text(encoding="utf-8").splitlines()), 3)

    async def test_images_paging_followup_and_separate_static_permissions(self):
        async with self.client(reader=True) as (session, package):
            search = await session.call_tool("research_public_web", {"question": "example"})
            self.assertFalse(search.isError, search.content)
            options = {"screenshot": True, "expand": True, "scroll": 12, "pdf_page": 1}
            reply = await session.call_tool(TOOL, {"url": URL, **options})
            self.assertFalse(reply.isError, reply.content)
            self.assertEqual([c.type for c in reply.content], ["text", "image"])
            self.assertEqual((reply.content[1].mimeType, reply.content[1].data), ("image/png", PNG))
            data = reply.structuredContent
            self.assertEqual(set(data), {"page", "receipt", "limitations"})
            self.assertNotIn(PNG, reply.content[0].text)
            self.assertEqual(json.loads(reply.content[0].text), data)
            self.assertEqual(data["receipt"]["requested_url"], URL)
            self.assertEqual(data["page"]["source_url"], "https://www.example.org/home")
            resume = {"url": data["receipt"]["requested_url"], "offset": data["page"]["next_offset"]}
            tail = await session.call_tool(TOOL, {**resume, **options})
            self.assertFalse(tail.isError, tail.content)
            self.assertEqual(tail.structuredContent["page"]["text"], "🌍")
            self.assertEqual(tail.content[1].data, PNG)
            self.assertEqual(tail.structuredContent["receipt"], data["receipt"])
            self.assertIn("No new requests", tail.structuredContent["limitations"][-1])
            self.assertIsNone(tail.structuredContent["page"]["next_offset"])
            self.assertEqual(len(data["page"]["text"]), 16000)
            joined = data["page"]["text"] + tail.structuredContent["page"]["text"]
            for part in (data, tail.structuredContent):
                self.assertEqual(part["page"]["text_sha256"], sha256(joined.encode()).hexdigest())
            invalid = await session.call_tool(TOOL, {**resume, **options, "offset": 16001})
            self.assertTrue(invalid.isError)
            self.assertIn("outside", invalid.content[0].text)
            calls = (package / "calls").read_text(encoding="utf-8").splitlines()
            self.assertEqual(list(map(json.loads, calls)), [[URL, 0, options]])
            follow = {"url": data["page"]["links"][0]["url"]}
            static = await session.call_tool("read_public_page", follow)
            self.assertTrue(static.isError)
            self.assertIn("Search first", static.content[0].text)
            failed = await session.call_tool(TOOL, {"url": URL + "bad"})
            self.assertTrue(failed.isError)
            self.assertIsNone(failed.structuredContent)
            self.assertTrue((await session.call_tool(TOOL, {"url": URL + "unconfirmed"})).isError)
            pdf = await session.call_tool(TOOL, {"url": URL + "book.pdf", "pdf_page": 10000})
            self.assertFalse(pdf.isError, pdf.content)
            self.assertEqual(pdf.structuredContent["page"]["page_number"], 10000)
            self.assertEqual(pdf.structuredContent["receipt"]["engine"], "poppler")
            replies = await asyncio.gather(*(session.call_tool(TOOL, follow) for _ in range(2)))
            for result in replies:
                self.assertFalse(result.isError, result.content)

    async def test_only_one_view_and_failed_refresh_drops_the_snapshot(self):
        async with self.client() as (session, package):
            await session.call_tool("research_public_web", {"question": "example"})
            first = {"url": URL}
            tail = {"url": URL, "offset": 16000}
            calls = package / "calls"
            # Different settings, another link, or offset zero each require a new render.
            for request in (first, {**tail, "scroll": 1}, tail, first, {"url": URL + "next"}, tail, first):
                reply = await session.call_tool(TOOL, request)
                self.assertFalse(reply.isError, reply.content)
            self.assertEqual(len(calls.read_text(encoding="utf-8").splitlines()), 7)
            (package / "corrupt").touch()
            failed = await session.call_tool(TOOL, first)
            self.assertTrue(failed.isError)
            self.assertIsNone(failed.structuredContent)
            (package / "corrupt").unlink()
            recovered = await session.call_tool(TOOL, tail)
            self.assertFalse(recovered.isError, recovered.content)
            self.assertEqual(len(calls.read_text(encoding="utf-8").splitlines()), 9)

    async def test_expired_snapshot_reopens_the_document(self):
        async with self.client(overrides="SNAPSHOT_SECONDS = 0.01") as (session, package):
            await session.call_tool("research_public_web", {"question": "example"})
            first = await session.call_tool(TOOL, {"url": URL})
            self.assertFalse(first.isError, first.content)
            await asyncio.sleep(0.05)
            result = await session.call_tool(TOOL, {"url": URL, "offset": 16000})
            self.assertFalse(result.isError, result.content)
            self.assertEqual(result.structuredContent["page"]["text"], "🌍")
            calls = (package / "calls").read_text(encoding="utf-8").splitlines()
            self.assertEqual([json.loads(line)[1] for line in calls], [0, 16000])

    async def test_permission_rechecked_before_snapshot_reuse(self):
        # Make returning the page's links evict the original search URL.
        async with self.client(overrides="BROWSER_HISTORY_LIMIT = 1") as (session, package):
            await session.call_tool("research_public_web", {"question": "example"})
            first = await session.call_tool(TOOL, {"url": URL})
            self.assertFalse(first.isError, first.content)
            tail = await session.call_tool(TOOL, {"url": URL, "offset": 16000})
            self.assertTrue(tail.isError)
            self.assertIn("recent search", tail.content[0].text)
            self.assertIsNone(tail.structuredContent)
            self.assertEqual(len((package / "calls").read_text(encoding="utf-8").splitlines()), 1)

    async def test_queued_part_uses_the_new_view_after_refresh(self):
        async with self.client() as (session, package):
            await session.call_tool("research_public_web", {"question": "example"})
            await session.call_tool(TOOL, {"url": URL})
            view = {"url": URL + "next"}
            old = await session.call_tool(TOOL, view)
            self.assertFalse(old.isError, old.content)
            (package / "revised").touch()
            refresh = asyncio.create_task(session.call_tool(TOOL, view))
            while not refresh.done() and not (package / "active").exists():
                await asyncio.sleep(0.01)
            tail = await session.call_tool(TOOL, {**view, "offset": 16000})
            new = await refresh
            self.assertFalse(new.isError, new.content)
            self.assertFalse(tail.isError, tail.content)
            self.assertEqual(tail.structuredContent["page"]["text"], "☀")
            digest = tail.structuredContent["page"]["text_sha256"]
            self.assertEqual(digest, new.structuredContent["page"]["text_sha256"])
            self.assertNotEqual(digest, old.structuredContent["page"]["text_sha256"])
            self.assertEqual(len((package / "calls").read_text(encoding="utf-8").splitlines()), 3)


if __name__ == "__main__":
    unittest.main()
