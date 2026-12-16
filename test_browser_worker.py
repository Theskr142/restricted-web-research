# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline checks of the host/guest exchange, page assembly and real optional runtime."""
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import browser_fetch
import browser_guest
import browser_worker as worker
import research
from research import ResearchError
from test_browser_pdf import sample_pdf


URL = "https://example.org/"
OPTIONS = dict(screenshot=False, expand=False, pdf_page=1, scroll=0)


def stream(*objects):
    return BytesIO(b"".join(json.dumps(obj).encode() + b"\n" for obj in objects))


def snapshot(text="Example", **extra):
    fields = dict(text=text, title="Test", limited=False, links=[], expanded=0, scroll_y=0,
                  document_height=800, viewport_height=800, image=None, page_number=None, page_count=None)
    return {**fields, **extra}


class TransportTests(unittest.TestCase):
    def test_binary_payload_round_trip_including_short_writes(self):
        class Partial(BytesIO):
            def write(self, buf):
                return super().write(buf[:1999])

        payload = bytes(range(256)) * 2300
        target = Partial()
        resource = browser_fetch.Resource(URL, "image/png", None, payload, 0)
        worker.transfer(target, resource, url=URL)
        worker.transfer(target)
        target.seek(0)
        with patch.object(sys, "stdin", SimpleNamespace(buffer=target)):
            self.assertEqual(browser_guest.receive(len(payload)),
                             (dict(media="image/png", charset=None, url=URL), payload))
            self.assertEqual(browser_guest.receive(0), ({}, b""))
        self.assertEqual(target.read(), b"")

    def test_partial_transfer_is_not_a_result(self):
        for raw in (b"", b'{"size":1}', b'{"size":true}\nx', b'{"size":2}\nx', b'{"size":4}\n1234'):
            with self.subTest(raw=raw), patch.object(sys, "stdin", SimpleNamespace(buffer=BytesIO(raw))):
                with self.assertRaises(ValueError):
                    browser_guest.receive(3)
        with self.assertRaises(BrokenPipeError):
            worker.transfer(SimpleNamespace(write=lambda data: 0))

    def test_full_unicode_and_image_fit_in_one_frame(self):
        result = dict(text="\U0001f30d" * research.BROWSER_CHARS,
                      image="a" * (4 * ((research.IMAGE_BYTES + 2) // 3)))
        output = BytesIO()
        with patch.object(sys, "stdout", SimpleNamespace(buffer=output)):
            browser_guest.send({"result": result})
        self.assertLess(output.tell(), research.MAX_WORKER_STDOUT)
        output.seek(0)
        self.assertEqual(worker.message(output), {"result": result})

    def test_guest_readiness_and_user_diagnostics(self):
        with self.assertRaisesRegex(ResearchError, "did not start"):
            worker.message(BytesIO(), ready=True)
        with self.assertRaisesRegex(ResearchError, "incomplete"):
            worker.message(BytesIO(b"{}"))
        for message in ("Chromium rendering timed out.", "Choose a PDF page from 1 to 2.",
                        "The PDF page image exceeds the 2 MiB limit."):
            with self.subTest(message=message), self.assertRaises(ResearchError) as exc:
                worker.message(stream({"error": message}))
            self.assertEqual(str(exc.exception), message)
        with self.assertRaisesRegex(ResearchError, "could not render") as exc:
            worker.message(stream({"error": "internal fixture diagnostic"}))
        self.assertNotIn("internal", str(exc.exception))

    def test_unavailable_asset_does_not_prevent_other_scripts_or_a_partial_snapshot(self):
        fetch = worker.OfflineSample()
        page = fetch.document(URL)
        output = stream({"ready": 1}, {"asset": URL + "absent", "kind": "image"},
                        {"asset": URL + "sample.js", "kind": "script"}, {"result": snapshot()})
        sent = BytesIO()
        result, declined = worker.exchange(SimpleNamespace(stdin=sent, stdout=output), page, fetch, OPTIONS)
        self.assertEqual((result, declined, fetch.requests), (snapshot(), 1, 2))
        sent.seek(0)
        with patch.object(sys, "stdin", SimpleNamespace(buffer=sent)):
            header, body = browser_guest.receive(5000)
            self.assertEqual((header["url"], body), (URL, page.body))
            self.assertEqual(browser_guest.receive(0), ({}, b""))
            self.assertIn(b"Rendered offline", browser_guest.receive(5000)[1])

    def test_excessive_resources_stop_before_another_transfer(self):
        fetch = worker.OfflineSample()
        page = fetch.document(URL)
        asset = {"asset": URL + "sample.js", "kind": "script"}
        process = SimpleNamespace(stdin=BytesIO(), stdout=stream({"ready": 1}, asset, asset))
        with patch.object(worker, "MAX_ASSET_MESSAGES", 1), self.assertRaisesRegex(ResearchError, "too many"):
            worker.exchange(process, page, fetch, OPTIONS)
        self.assertEqual(fetch.requests, 2)


class PageTests(unittest.TestCase):
    def setUp(self):
        self.fetch = worker.OfflineSample()
        self.doc = self.fetch.document(URL)

    def result(self, view, offset=0, **options):
        return worker.result(view, self.doc, URL + "#section", offset, OPTIONS, self.fetch, 1, **options)

    def test_bounded_text_and_continuations_have_the_same_digest(self):
        text = "\u96ea" * 15999 + "\U0001f30d" + "\nMore" * 3300
        data = self.result(snapshot(text))
        first = data["page"]
        self.assertEqual(first["next_offset"], 16000)
        second = self.result(snapshot(text), first["next_offset"])["page"]
        self.assertEqual(second["next_offset"], 32000)
        third = self.result(snapshot(text), second["next_offset"])["page"]
        full = self.result(snapshot(text), all_text=True)["page"]
        self.assertEqual(first["text"] + second["text"] + third["text"], full["text"])
        self.assertIsNone(third["next_offset"])
        self.assertIsNone(full["next_offset"])
        for part in (first, second, third, full):
            self.assertEqual(part["text_sha256"], sha256(text.encode()).hexdigest())
        self.assertEqual(data["receipt"]["requested_url"], URL + "#section")
        self.assertEqual(data["receipt"]["blocked_resources"], 1)
        self.assertTrue(any("unavailable" in note for note in data["limitations"]))
        with self.assertRaisesRegex(ResearchError, "outside"):
            self.result(snapshot(text), len(text))

    def test_links_are_labeled_deduplicated_and_local_to_the_source_site(self):
        links = [{"url": url, "label": "  Read\nmore "} for url in (
            URL + "#here", URL + "more#first", URL + "more#later", "https://other.example.org/",
            "https://www.example.org/two", "https://example.com/")]
        result = self.result(snapshot("", links=links))
        self.assertEqual(result["page"]["links"], [
            {"label": "Read more", "url": URL + "more"},
            {"label": "Read more", "url": "https://www.example.org/two"},
        ])

    def test_view_options_are_checked_before_starting_the_emulator(self):
        with patch.object(worker.vm, "renderer") as render:
            with self.assertRaisesRegex(ResearchError, "PDF document"):
                worker.browse(URL, 0, dict(OPTIONS, pdf_page=2), self.fetch, qemu=Path("fixture"))
            with self.assertRaisesRegex(ResearchError, "PDF page"):
                worker.browse(URL, 0, dict(OPTIONS, expand=True), Book(), qemu=Path("fixture"))
            with self.assertRaises(ValueError):
                worker.browse(URL, 1, OPTIONS, self.fetch, qemu=Path("fixture"), all_text=True)
            render.assert_not_called()

    def test_empty_text_and_too_many_pdf_pages(self):
        with self.assertRaisesRegex(ResearchError, "No readable"):
            self.result(snapshot(" \n"))
        self.doc = Book().document(URL)
        with self.assertRaisesRegex(ResearchError, "10,000"):
            self.result(snapshot(page_number=1, page_count=10001))

    def test_clipped_snapshot_warns_even_when_there_are_no_more_parts(self):
        result = self.result(snapshot("Visible part", limited=True), all_text=True)
        self.assertIsNone(result["page"]["next_offset"])
        self.assertNotIn("limited", result["page"])
        self.assertTrue(any("extraction limit" in note for note in result["limitations"]))
        with self.assertRaises(ValueError):
            self.result(snapshot(limited=1))


class Book(worker.OfflineSample):
    def document(self, url):
        return self.resource(url, "application/pdf", sample_pdf())


class Article(worker.OfflineSample):
    def document(self, url):
        prefix = b"""<!doctype html><meta charset="utf-8"><title>Long article</title>
            <link rel="stylesheet" href="/style.css"><h1 id="result">Waiting</h1>
            <script src="/app.js"></script>
            <details><summary>Read more</summary>Expanded</details><p class="omit">Skip me</p>
            <a href="/next">Next article</a><pre>"""
        return self.resource(url, "text/html", prefix + "Hello \u96ea \U0001f30d\n".encode() * 20000 + b"</pre>")

    def asset(self, url, kind):
        responses = {
            ("style.css", "stylesheet"): ("text/css", b".omit {display:none}"),
            ("app.js", "script"): ("text/javascript", b"""fetch('/data.json').then(r=>r.json()).then(d=>{
                document.getElementById('result').textContent=d.title;
            })"""),
            ("data.json", "fetch"): ("application/json", b'{"title":"Loaded by JavaScript"}'),
        }
        # Chromium can report fetch() as either Fetch or XHR to the interceptor.
        key = url.removeprefix(URL), "fetch" if kind == "xhr" else kind
        if key not in responses:
            raise ResearchError("No such fixture.")
        return self.resource(url, *responses[key])


@unittest.skipUnless(os.environ.get("RWR_TEST_BROWSER") == "1", "Optional installed browser test")
class InstalledBrowserTests(unittest.TestCase):
    """Opt in after setup. The real guest gets synthetic resources only."""

    def test_javascript_styles_expansion_lazy_data_and_long_unicode(self):
        options = dict(OPTIONS, screenshot=True, scroll=1, expand=True)
        result = worker.browse(URL, 0, options, Article(), all_text=True)
        page = result["page"]
        self.assertEqual(page["title"], "Long article")
        self.assertEqual((page["expanded"], page["scroll_y"]), (1, 800))
        self.assertIn("Loaded by JavaScript", page["text"][:200])
        self.assertIn("Expanded", page["text"][:200])
        self.assertNotIn("Skip me", page["text"][:200])
        self.assertEqual(page["text"].count("Hello \u96ea \U0001f30d"), 20000)
        self.assertEqual(page["links"], [{"label": "Next article", "url": URL + "next"}])
        self.assertEqual(result["receipt"]["requests"], 4)
        self.assertIsNone(page["next_offset"])
        self.assertTrue(result["image"])

    def test_pdf_text_and_image(self):
        options = dict(OPTIONS, screenshot=True, pdf_page=2)
        result = worker.browse(URL, 0, options, Book())
        page = result["page"]
        self.assertEqual((page["page_number"], page["page_count"], page["text"]), (2, 2, "Second page"))
        self.assertEqual(result["receipt"]["engine"], "poppler")
        self.assertTrue(result["image"])


if __name__ == "__main__":
    unittest.main()
