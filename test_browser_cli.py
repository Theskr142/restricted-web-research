# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the browser's public CLI and worker contract without a VM or network."""
import base64
from contextlib import redirect_stderr
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import research


URL = "https://example.org/雪#details"
PNG = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4"
       "nGNIK+8AAAKsAWZyOF2nAAAAAElFTkSuQmCC")
DEFAULTS = {"screenshot": False, "expand": False, "scroll": 0, "pdf_page": 1}


def response(text="Snow 雪 🌍", *, url=URL, offset=0, image=False, pdf=None):
    end = min(offset + 16000, len(text))
    page = {
        "source_url": url.partition("#")[0], "title": "Sample", "text": text[offset:end],
        "offset": offset, "next_offset": end if end < len(text) else None,
        "total_characters": len(text), "text_sha256": sha256(text.encode()).hexdigest(),
        "content_type": "application/pdf" if pdf else "text/html",
        "links": [] if pdf else [{"label": "Next", "url": "https://example.org/next"}],
        "expanded": 0, "scroll_y": 0, "document_height": 0 if pdf else 1600,
        "viewport_height": 0 if pdf else 800, "page_number": pdf, "page_count": 10000 if pdf else None,
    }
    receipt = {"requested_url": url, "browser_render_observed": True, "engine": "poppler" if pdf else "chromium",
               "requests": 1, "bytes_received": 64000, "redirect_count": 0, "blocked_resources": 0}
    return {"page": page, "image": PNG if image else None, "receipt": receipt, "limitations": ["Fixture only."]}


class BrowserContractTests(unittest.TestCase):
    def parse(self, *args):
        with patch.object(sys, "argv", ["research.py", *args]):
            return research.parse_args()

    def test_session_preserves_defaults_and_explicit_limits(self):
        for flags, options, offset, timeout in (
            ([], DEFAULTS, 0, 120),
            (["--screenshot", "--expand", "--scroll", "12", "--pdf-page", "10000",
              "--offset", "511999", "--timeout", "40"],
             dict(screenshot=True, expand=True, scroll=12, pdf_page=10000), 511999, 40),
        ):
            with self.subTest(flags=flags):
                args = self.parse("--browse", *flags)
                cmd, _ = research.session_command(args.codex, args.timeout, args.provider, args.offset,
                                                  browser_options=args.browser_options)
                session = self.parse(*cmd[cmd.index("--worker-session"):])
                self.assertTrue(session.worker_session)
                for parsed in (args, session):
                    self.assertEqual((parsed.provider, parsed.codex), ("browser", None))
                    self.assertEqual((parsed.browser_options, parsed.offset, parsed.timeout),
                                     (options, offset, timeout))

    def test_browser_flags_cannot_mix_with_search_or_static_reads(self):
        for flags in (
            "--browse --provider codex", "--browse --provider mwmbl", "--browse --codex fixture",
            "--browse --read-page", "--screenshot", "--expand", "--scroll 0", "--pdf-page 1",
            "--read-page --screenshot", "--provider mwmbl --offset 0", "--browse --self-test --offset 0",
            "--browse --self-test --expand", "--browse --self-test --timeout 7",
            "--browse --scroll -1", "--browse --scroll 13", "--browse --scroll 1.5",
            "--browse --pdf-page 0", "--browse --pdf-page 10001", "--browse --pdf-page first",
            "--browse --offset -1", "--browse --offset 512000", "--browse --timeout 0",
            "--all-text", "--read-page --all-text", "--browse --self-test --all-text",
            "--browse --offset 1 --all-text",
        ):
            with self.subTest(flags=flags), redirect_stderr(io.StringIO()) as usage:
                with self.assertRaises(SystemExit) as error:
                    self.parse(*flags.split())
                self.assertEqual(error.exception.code, 2)
                self.assertIn("--browse", usage.getvalue())

    def test_worker_options_use_exact_types_and_keys(self):
        for change in ({"expand": 1}, {"screenshot": "yes"}, {"scroll": False}, {"pdf_page": True},
                       {"scroll": 13}, {"pdf_page": 0}, {"extra": 1}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                research.validate_browser_options({**DEFAULTS, **change}, 0)
        for offset in (False, -1, 512000):
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                research.validate_browser_options(DEFAULTS, offset)
        with self.assertRaises(ValueError):
            research.validate_browser_options({"expand": True}, 0)

    def test_redirect_retains_requested_url_and_requires_matching_receipt(self):
        data = response()
        data["page"]["source_url"] = "https://www.example.org/snow"
        data["receipt"].update(redirect_count=1, requests=2)
        research.validate_browser_result(data, URL, 0, DEFAULTS)
        data["receipt"]["redirect_count"] = 0
        with self.assertRaises(ValueError):
            research.validate_browser_result(data, URL, 0, DEFAULTS)

    def test_inconsistent_receipts_offsets_hashes_and_unicode_are_rejected(self):
        for key, value in (
            ("browser_render_observed", 1), ("requested_url", URL + "other"), ("engine", "poppler"),
            ("requests", 0), ("requests", 49), ("bytes_received", True), ("bytes_received", 24 * 1024**2 + 1),
            ("redirect_count", 1), ("blocked_resources", -1), ("hosted_search_observed", True),
            ("offset", False), ("total_characters", 100), ("next_offset", 1), ("text_sha256", "0" * 64),
            ("text", "\ud83c"), ("title", "\udf0d"), ("page_number", 1), ("source_url", URL),
            ("links", [{"label": "\ud83c", "url": URL}]), ("limitations", ["\ud83c"]), ("results", []),
        ):
            data = response()
            if key in data["receipt"] or key == "hosted_search_observed":
                data["receipt"][key] = value
            elif key in data["page"]:
                data["page"][key] = value
            else:
                data[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                research.validate_browser_result(data, URL, 0, DEFAULTS)

    def test_pdf_page_and_screenshot_must_match_request(self):
        options = dict(DEFAULTS, screenshot=True, pdf_page=2)
        valid = response("", image=True, pdf=2)
        research.validate_browser_result(valid, URL, 0, options)
        for change in ({"page_number": 3}, {"page_count": 1}, {"page_count": 10001},
                       {"links": [{"label": "Next", "url": URL}]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                data = response("", image=True, pdf=2)
                data["page"].update(change)
                research.validate_browser_result(data, URL, 0, options)
        raw = base64.b64decode(PNG)
        for image in (None, "not base64", base64.b64encode(raw[:-1]).decode(),
                      base64.b64encode(raw[:16] + bytes(4) + raw[20:]).decode()):
            with self.subTest(image=image), self.assertRaises(ValueError):
                research.validate_browser_result(dict(valid, image=image), URL, 0, options)
        with self.assertRaises(ValueError):
            research.validate_browser_result(valid, URL, 0, dict(options, screenshot=False))
        with self.assertRaises(ValueError):
            research.validate_browser_result(response("", pdf=2), URL, 0, dict(options, screenshot=False))


FAKE_WORKER = """
import json, sys, time
from pathlib import Path

root = Path(__file__).resolve().parent
request = json.load(sys.stdin.buffer)
(root / "called").write_text(json.dumps([sys.argv[1:], request]), encoding="utf-8")
Path("scratch-file").touch()
if request["url"].endswith("/slow"):
    time.sleep(30)
if request["url"].endswith("/failed"):
    print(json.dumps({"error": "Could not render the fixture."}), file=sys.stderr)
    sys.exit(1)
sys.stdout.buffer.write((root / "response").read_bytes())
"""


class BrowserCliTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.package = self.root / "Browser 雪"
        self.package.mkdir()
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()
        for name in ("research.py", "win_worker.py"):
            shutil.copyfile(Path(__file__).with_name(name), self.package / name)
        for name in ("browser_fetch.py", "browser_guest.py", "browser_dom.js", "browser_chromium.py",
                     "browser_pdf.py", "page_reader.py"):
            (self.package / name).touch()
        (self.package / "browser_vm.py").write_text(
            "from pathlib import Path\nIMAGE = Path(__file__).parent\nBOOT_FILES = ('installed',)\n"
            "def find_qemu(): return IMAGE / 'fixture'\n", encoding="utf-8")
        (self.package / "installed").touch()
        (self.package / "browser_worker.py").write_text(FAKE_WORKER, encoding="utf-8")
        self.called = self.package / "called"

    def cli(self, *args, url=URL, reply=None):
        self.called.unlink(missing_ok=True)
        if reply is not None:
            data = reply if isinstance(reply, bytes) else json.dumps(reply, ensure_ascii=False).encode()
            (self.package / "response").write_bytes(data)
        scratch = str(self.scratch)
        env = dict(os.environ, PATH=scratch, TMPDIR=scratch, TMP=scratch, TEMP=scratch)
        stdin = url if isinstance(url, bytes) else (url + "\r\n").encode("utf-8-sig")
        run = subprocess.run([sys.executable, "-I", "-S", str(self.package / "research.py"), "--browse", *args],
                             cwd=self.root, env=env, input=stdin, capture_output=True, timeout=25)
        self.assertEqual(list(self.scratch.iterdir()), [])
        return run

    def test_page_resume_preserves_full_unicode_digest_and_actions(self):
        text = "雪" * 16000 + "🌍"
        chunks = []
        for offset, flags, options in ((0, [], DEFAULTS), (16000, ["--offset", "16000", "--expand",
                                       "--screenshot", "--scroll", "12"],
                                       dict(DEFAULTS, screenshot=True, expand=True, scroll=12))):
            reply = response(text, offset=offset, image=options["screenshot"])
            if offset:
                reply["page"].update(expanded=2, scroll_y=9600, document_height=10400)
            run = self.cli(*flags, reply=reply)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(run.stderr, b"")
            self.assertEqual(json.loads(self.called.read_bytes()), [[], {"url": URL, "offset": offset, **options}])
            result = json.loads(run.stdout)
            self.assertEqual(result, reply)
            chunks.append(result["page"]["text"])
        self.assertEqual(sha256("".join(chunks).encode()).hexdigest(), result["page"]["text_sha256"])

    def test_pdf_page_request(self):
        url = "https://example.org/book.pdf"
        reply = response("", url=url, image=True, pdf=10000)
        run = self.cli("--pdf-page", "10000", "--screenshot", url=url, reply=reply)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout), reply)
        request = json.loads(self.called.read_bytes())[1]
        self.assertEqual(request, dict(DEFAULTS, url=url, offset=0, screenshot=True, pdf_page=10000))

    def test_whole_view_needs_the_entire_text_and_matching_digest(self):
        text = "Snow \u96ea \U0001f30d\n" * 17000
        reply = response(text)
        run = self.cli("--all-text", reply=reply)
        self.assertEqual((run.returncode, run.stdout), (1, b""))
        self.assertIn("Unexpected browser worker response", json.loads(run.stderr)["error"])
        reply["page"].update(text=text, next_offset=None)
        run = self.cli("--all-text", reply=reply)
        self.assertEqual((run.returncode, run.stderr), (0, b""))
        self.assertEqual(json.loads(self.called.read_bytes())[1], dict(DEFAULTS, url=URL, offset=0, all_text=True))
        self.assertEqual(json.loads(run.stdout), reply)
        run = self.cli(reply=reply)
        self.assertEqual((run.returncode, run.stdout), (1, b""))
        reply["page"]["text_sha256"] = "0" * 64
        self.assertEqual(self.cli("--all-text", reply=reply).returncode, 1)

    def test_self_test_and_missing_runtime(self):
        url = "https://example.org/"
        reply = response("Rendered offline\nInside details", url=url, image=True)
        reply["page"]["expanded"] = 1
        run = self.cli("--self-test", reply=reply)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(self.called.read_bytes()), [
            ["--self-test"], dict(DEFAULTS, url=url, offset=0, screenshot=True, expand=True)])
        result = json.loads(run.stdout)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["engine"], "chromium")
        self.assertIs(result["javascript_rendered"], True)
        self.assertIs(result["screenshot_captured"], True)
        self.assertIs(result["website_contacted"], False)
        self.assertIs(result["search_performed"], False)
        run = self.cli("--self-test", reply=response("Rendered offline", url=url, image=True))
        self.assertEqual(run.returncode, 1)
        self.assertEqual(run.stdout, b"")
        self.assertIn("offline browser check failed", json.loads(run.stderr)["error"])
        pdf = response("Rendered offline\nInside details", url=url, image=True, pdf=1)
        run = self.cli("--self-test", reply=pdf)
        self.assertEqual(run.returncode, 1)
        self.assertIn("offline browser check failed", json.loads(run.stderr)["error"])
        (self.package / "installed").unlink()
        run = self.cli("--self-test")
        self.assertEqual(run.returncode, 1)
        self.assertEqual(run.stdout, b"")
        self.assertIn("setup_browser.py", json.loads(run.stderr)["error"])
        self.assertFalse(self.called.exists())

    def test_invalid_input_fails_before_starting_worker(self):
        for url, message in (("ordinary search terms", "HTTPS URL"), (b"https://example.org/\xff", "UTF-8")):
            with self.subTest(url=url):
                run = self.cli(url=url)
                self.assertEqual(run.returncode, 1)
                self.assertEqual(run.stdout, b"")
                self.assertIn(message, json.loads(run.stderr)["error"])
                self.assertFalse(self.called.exists())

    def test_malformed_worker_output_is_a_json_error(self):
        for raw in (b'{"page":', b'{"title":"\xff"}'):
            with self.subTest(raw=raw):
                run = self.cli(reply=raw)
                self.assertEqual(run.returncode, 1, run.stderr)
                self.assertEqual(run.stdout, b"")
                self.assertIn("Unexpected browser worker response", json.loads(run.stderr)["error"])

    def test_deadline_error_and_invalid_receipt_release_no_results(self):
        bad = response()
        bad["receipt"]["browser_render_observed"] = False
        for url, message, flags in (("https://example.org/slow", "Browser timed out", ["--timeout", "1"]),
                                    ("https://example.org/failed", "Could not render the fixture", []),
                                    (URL, "Unexpected browser worker response", [])):
            with self.subTest(url=url):
                run = self.cli(*flags, url=url, reply=bad)
                self.assertEqual(run.returncode, 1, run.stderr)
                self.assertEqual(run.stdout, b"")
                error = json.loads(run.stderr)
                self.assertEqual(set(error), {"error"})
                self.assertIn(message, error["error"])
