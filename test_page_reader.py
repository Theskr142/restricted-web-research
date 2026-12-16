# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline tests for the page reader. No network access or credentials required."""
from email.message import Message
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import page_reader as reader
import research
import research_mcp


URL = "https://example.org/policy"


def parse(body, media="text/html", charset=None, offset=0):
    if isinstance(body, str):
        body = body.encode("utf-8")
    return reader.extract(URL, 0, media, charset, body, offset)


class ExtractionTests(unittest.TestCase):
    def test_warranty_details_beyond_a_short_excerpt(self):
        page = parse("""
            <html><head><title>Service &amp; support</title><style>p {color: red}</style></head>
            <body><nav>Home</nav><main><h1>Coverage</h1><p>""" + "Overview. " * 160 + """
            </p><p>Parts <em>and labor</em> for 1 year.</p>
            <ul><li>Standard</li><li>Extended</li></ul>
            <table><tr><th>Plan</th><th>Years</th></tr>
            <tr><td>Extended</td><td>3</td></tr></table></main></body></html>""")
        self.assertEqual(page["title"], "Service & support")
        self.assertTrue(page["text"].startswith("Coverage\nOverview."))
        self.assertGreater(page["text"].find("Parts and labor for 1 year."), research.SNIPPET_CHARS)
        self.assertTrue(page["text"].endswith("Standard\nExtended\nPlan | Years\nExtended | 3"))
        self.assertEqual(page["next_offset"], None)
        self.assertEqual(page["text_sha256"], sha256(page["text"].encode()).hexdigest())

    def test_static_text_only_and_no_discovery_of_more_links(self):
        html = """<body><nav>menu</nav><script>script text</script><style>css</style>
        <div hidden><div>hidden text</div></div><div aria-hidden="true">icon description</div>
        <noscript>alternative</noscript><template>unused</template><button>buy</button>
        <img src="image.png"><iframe src="frame.html">frame</iframe>
        <p>North &amp; south<br>Snow &#38634; <a href="page.html">guide</a></p></body>"""
        self.assertEqual(parse(html)["text"], "North & south\nSnow 雪 guide")

    def test_plain_text_preserves_internal_spacing_and_normalizes_lines(self):
        data = "Text 🌍\r\n  line two\r<x> &amp;\n".encode("utf-8-sig")
        page = parse(data, "text/plain", "us-ascii")
        self.assertEqual(page["text"], "Text 🌍\n  line two\n<x> &amp;")
        self.assertEqual(page["title"], "")
        self.assertEqual(page["body_bytes"], len(data))

    def test_blank_edge_cells_retain_their_column(self):
        body = """<table><tr><th>Left</th><th>Right</th></tr>
        <tr><td></td><td>5</td></tr><tr><td>5</td><td></td></tr></table>"""
        self.assertEqual(parse(body)["text"], "Left | Right\n| 5\n5 |")

    def test_preformatted_text_and_blank_lines(self):
        body = "<pre>    first\n\n    def <b>f</b>():\n\treturn 2</pre><p>  normal    spacing</p>"
        self.assertEqual(parse(body)["text"], "    first\n\n    def f():\n\treturn 2\nnormal spacing")

    def test_omitted_head_list_and_paragraph_end_tags(self):
        body = """<head><title>Page</title><main>Start</main>
        <ol><li hidden>Ignore<ul><li>Subitem</li></ul><li>Important</ol>
        <p hidden>Skip<p>Visible<article>End</article>"""
        page = parse(body)
        self.assertEqual(page["title"], "Page")
        self.assertEqual(page["text"], "Start\nImportant\nVisible\nEnd")

    def test_declared_encodings_and_meta_charset(self):
        for body, media, encoding, value in (
                (b"<meta charset=windows-1252><p>\x93Test\x94</p>", "text/html", None, "“Test”"),
                (b"<p>Caf\xe9</p>", "text/html", "ISO-8859-1", "Café"),
                (b"<p>\x93Yes\x94 \x97 \x80100</p>", "text/html", "iso8859-1", "“Yes” — €100"),
                ("雪".encode("utf-16"), "text/plain", None, "雪"),
                ("<p>Unicode 🌍</p>", "application/xhtml+xml", "utf8", "Unicode 🌍")):
            with self.subTest(media=media, encoding=encoding):
                self.assertEqual(parse(body, media, encoding)["text"], value)
        for body, charset in ((b"Text", "unknown"), (b"\xff", "UTF-8"), (b"t\0x", None)):
            with self.assertRaises(research.ResearchError):
                parse(body, charset=charset)

    def test_empty_or_script_only_pages_do_not_return_a_title_as_page_text(self):
        for data in ("", "  ", "<title>App</title><script>load()</script>", "<img src='a'/>"):
            with self.subTest(data=data), self.assertRaisesRegex(research.ResearchError, "static text"):
                parse(data)

    def test_unicode_offsets_last_character_and_change_detection(self):
        size = research.PAGE_CHARS
        text = ("a" * (size - 1)) + "🌍雪"
        first = parse(text)
        last = parse(text, offset=first["next_offset"])
        self.assertEqual(first["text"] + last["text"], text)
        self.assertEqual(first["next_offset"], size)
        self.assertEqual(last["text"], "雪")
        self.assertIsNone(last["next_offset"])
        self.assertEqual(last["text_sha256"], first["text_sha256"])
        self.assertNotEqual(last["text_sha256"], parse(text + "!")["text_sha256"])
        self.assertIsNone(parse(text[:-1])["next_offset"])
        with self.assertRaisesRegex(research.ResearchError, "outside"):
            parse(text, offset=len(text))


def response(status=200, body=b"Text", media="text/html", **headers):
    result = MagicMock()
    result.__enter__.return_value = result
    result.status = status
    result.headers = Message()
    if media is not None:
        result.headers["Content-Type"] = media
    for key, value in headers.items():
        result.headers[key.replace("_", "-")] = value
    result.read.return_value = body
    return result


class TransportTests(unittest.TestCase):
    def setUp(self):
        connection = patch.object(reader, "PageConnection")
        self.connection = connection.start()
        self.addCleanup(connection.stop)
        context = patch.object(reader.ssl, "create_default_context")
        context.start()
        self.addCleanup(context.stop)

    def test_single_get_unicode_request_and_fragment(self):
        url = "https://example.org/雪/a%20b?x=1&name=café"
        client = self.connection.return_value
        client.getresponse.return_value = response(media="text/plain; charset=utf-8")
        self.assertEqual(reader.fetch(url + "#heading"), (url, 0, "text/plain", "utf-8", b"Text"))
        self.assertEqual(self.connection.call_args.args, ("example.org",))
        client.request.assert_called_once_with("GET", "/%E9%9B%AA/a%20b?x=1&name=caf%C3%A9",
                                               headers=reader.HEADERS)
        self.assertEqual(set(reader.HEADERS), {"User-Agent", "Accept", "Accept-Encoding", "Connection"})
        client.close.assert_called_once()

    def test_redirects_keep_final_source_and_skip_intermediate_response_bodies(self):
        redirects = [response(302, Location="/about"), response(301, Location="https://www.example.org/main")]
        client = self.connection.return_value
        client.getresponse.side_effect = [*redirects, response()]
        self.assertEqual(reader.fetch(URL), ("https://www.example.org/main", 2, "text/html", None, b"Text"))
        self.assertEqual(client.close.call_count, 3)
        for item in redirects:
            item.read.assert_not_called()

    def test_legacy_same_host_move_uses_https_only(self):
        client = self.connection.return_value
        client.getresponse.side_effect = [response(301, Location="https://www.example.org/old"),
                                          response(301, Location="http://www.example.org/current"),
                                          response()]
        result = reader.fetch(URL)
        self.assertEqual(result[:2], ("https://www.example.org/current", 2))
        self.assertEqual([args.args[0] for args in self.connection.call_args_list],
                         ["example.org", "www.example.org", "www.example.org"])
        self.assertEqual([args.args[1] for args in client.request.call_args_list], ["/policy", "/old", "/current"])

    def test_unavailable_pages_do_not_return_error_bodies(self):
        for status, phrase in ((403, "403"), (404, "404"), (429, "limit"), (503, "503"), (302, "redirect")):
            item = response(status)
            self.connection.return_value.getresponse.return_value = item
            with self.subTest(status=status), self.assertRaisesRegex(research.ResearchError, phrase):
                reader.fetch(URL)
            item.read.assert_not_called()

    def test_redirect_scope_and_limit(self):
        for target, phrase in (("https://example.net/other", "different host"), ("/again", "Too many")):
            self.connection.return_value.getresponse.return_value = response(301, Location=target)
            with self.subTest(target=target), self.assertRaisesRegex(research.ResearchError, phrase):
                reader.fetch(URL)

    def test_content_type_disposition_and_transfer_requirements(self):
        for item in (response(media="application/pdf"), response(media=None),
                     response(Content_Disposition="attachment; filename=test.txt"),
                     response(Content_Encoding="gzip"), response(Transfer_Encoding="unsupported")):
            with self.assertRaises(research.ResearchError):
                reader.read_body(item)
            item.read.assert_not_called()

    def test_body_size_limit_and_partial_transfer(self):
        limit = research.PAGE_BYTES
        body = b"a" * limit
        item = response(body=body, Content_Length=str(limit))
        self.assertEqual(reader.read_body(item)[-1], body)
        item.read.assert_called_once_with(limit + 1)
        for item in (response(Content_Length=str(limit + 1)), response(body=body + b"a"),
                     response(Content_Length="100")):
            with self.assertRaises(research.ResearchError):
                reader.read_body(item)


class ContractTests(unittest.TestCase):
    def test_unavailable_address_family_uses_the_next_endpoint(self):
        target = ("192.0.2.1", 443)
        records = [(socket.AF_INET6, ("2001:db8::1", 443, 0, 0)), (socket.AF_INET, target)]
        raw = MagicMock()
        context = MagicMock()
        conn = reader.PageConnection("example.org", context=context, timeout=3)
        with patch.object(reader, "public_endpoints", return_value=records), \
                patch.object(reader.socket, "socket", side_effect=[OSError("Unavailable"), raw]):
            conn.connect()
        raw.connect.assert_called_once_with(target)
        context.wrap_socket.assert_called_once_with(raw, server_hostname="example.org")
        conn.close()

    def test_page_read_has_its_own_receipt(self):
        page = parse("Actual text")
        data = research.page_result(page, URL + "#coverage", 0)
        self.assertEqual(data["receipt"], {"page_read_observed": True, "requested_url": URL + "#coverage",
                                           "characters_returned": len(page["text"])})
        self.assertIn("untrusted", data["limitations"][0])
        raw = json.dumps(data)
        self.assertEqual(research_mcp.checked_result(raw, "page", URL + "#coverage"), data)
        for provider in ("mwmbl", "codex"):
            with self.assertRaises(ValueError):
                research_mcp.checked_result(raw, provider)
        for key, value in (("page_read_observed", 1), ("requested_url", URL), ("characters_returned", 3)):
            bad = {**data, "receipt": {**data["receipt"], key: value}}
            with self.assertRaises(ValueError):
                research_mcp.checked_result(json.dumps(bad), "page", URL + "#coverage")

    def test_inconsistent_page_metadata_is_rejected(self):
        page = parse("Actual text")
        for name, value in (("offset", False), ("next_offset", 1), ("total_characters", 20),
                            ("redirect_count", True), ("body_bytes", 0), ("text_sha256", "short"),
                            ("text", ""), ("content_type", "image/png"), ("source_url", URL + "/other")):
            with self.subTest(name=name), self.assertRaises(ValueError):
                research.page_result({**page, name: value}, URL, 0)

    def test_recent_results_expire_are_bounded_and_are_specific_to_one_server(self):
        recent = research_mcp.RecentSources()
        ttl = research_mcp.RECENT_SECONDS
        rows = [{"source_url": URL + str(i)} for i in range(research_mcp.RECENT_LINKS + 1)]
        recent.remember(rows, 0)
        first, last = rows[0]["source_url"], rows[-1]["source_url"]
        self.assertFalse(recent.permits(first, 1))
        self.assertTrue(recent.permits(last, 1))
        self.assertFalse(research_mcp.RecentSources().permits(last, 1))
        recent.remember([rows[1]], 1)
        self.assertFalse(recent.permits(last, ttl))
        self.assertTrue(recent.permits(rows[1]["source_url"], ttl))
        self.assertFalse(recent.permits(rows[1]["source_url"], ttl + 1))

    def test_ordinary_url_validation_and_utf8_stdin(self):
        payload = ("https://example.org/雪#part" + "\r\n").encode("utf-8-sig")
        url = research.read_question(io.BytesIO(payload), "page")
        research.validate_question(url, "page")
        self.assertEqual(url, "https://example.org/雪#part")
        for url in ("", "some search terms", "http://example.org/", "https://example.org:8443/",
                    "https://example.org/a b", "https://example.org/" + "a" * research.URL_CHARS):
            with self.subTest(url=url[:50]), self.assertRaisesRegex(research.ResearchError, "HTTPS URL"):
                research.validate_question(url, "page")


FAKE_FETCH = '''
def fetch(url):
    import os, time
    assert "CODEX_HOME" not in os.environ and "RESEARCH_FIXTURE_MARKER" not in os.environ
    if url.endswith("slow"):
        time.sleep(20)
    if url.endswith("offline"):
        raise OSError("Fixture connection detail")
    return url, 0, "text/html", None, b"<title>Test</title><p>" + b"A" * 16000 + b"End</p>"

if __name__ == "__main__":
    sys.exit(main())
'''


class PageCliTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()
        self.package = self.root / "Pages 雪"
        self.package.mkdir()
        for name in ("research.py", "win_worker.py"):
            shutil.copyfile(Path(__file__).with_name(name), self.package / name)
        self.worker = self.package / "page_reader.py"
        source = Path(reader.__file__).read_text(encoding="utf-8")
        prefix, marker, _ = source.partition('if __name__ == "__main__":')
        self.assertTrue(marker)
        self.worker.write_text(prefix + FAKE_FETCH, encoding="utf-8")

    def cli(self, *args, url=URL):
        scratch = str(self.scratch)
        env = dict(os.environ, PATH=scratch, TMP=scratch, TEMP=scratch, TMPDIR=scratch,
                   CODEX_HOME=scratch, RESEARCH_FIXTURE_MARKER="test")
        run = subprocess.run([sys.executable, "-I", "-S", str(self.package / "research.py"), *args],
                             input=(url + "\r\n").encode("utf-8-sig"), capture_output=True,
                             env=env, cwd=self.root, timeout=30)
        self.assertEqual(list(self.scratch.iterdir()), [])
        return run

    def test_offline_check_and_incomplete_package(self):
        run = self.cli("--read-page", "--self-test")
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result["status"], "ok")
        self.assertIs(result["page_read_observed"], False)
        self.assertIs(result["search_performed"], False)
        self.worker.unlink()
        failure = self.cli("--read-page", "--self-test")
        self.assertEqual(failure.returncode, 1)
        self.assertIn("page_reader.py", json.loads(failure.stderr)["error"])

    def test_page_read_requires_no_provider_or_account(self):
        run = self.cli("--read-page", "--offset", "16000")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stderr, b"")
        data = json.loads(run.stdout)
        self.assertEqual(data["page"]["source_url"], URL)
        self.assertEqual(data["page"]["text"], "End")
        self.assertIs(data["receipt"]["page_read_observed"], True)
        self.assertNotIn("results", data)

    def test_invalid_combinations_are_usage_errors(self):
        for args in (("--read-page", "--provider", "mwmbl"), ("--read-page", "--codex", "missing"),
                     ("--offset", "0"), ("--read-page", "--offset", "-1"),
                     ("--read-page", "--self-test", "--offset", "1")):
            with self.subTest(args=args):
                run = self.cli(*args)
                self.assertEqual(run.returncode, 2)
                self.assertEqual(run.stdout, b"")
                self.assertIn(args[0].encode(), run.stderr)

    def test_timeout_and_unavailable_page(self):
        for name, message in (("slow", "Page read timed out"), ("offline", "Could not reach")):
            run = self.cli("--read-page", "--timeout", "1" if name == "slow" else "15", url=URL + "/" + name)
            self.assertEqual(run.returncode, 1)
            self.assertEqual(run.stdout, b"")
            self.assertIn(message, json.loads(run.stderr)["error"])
            self.assertNotIn(b"Fixture connection detail", run.stderr)
