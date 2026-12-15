# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise anonymous search offline. No live provider or Codex account is used."""
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import mwmbl_search
import research
import research_mcp


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.response = MagicMock()
        self.response.__enter__.return_value = self.response
        self.response.status = 200
        self.response.headers.get_content_type.return_value = "application/json"
        self.response.getheader.return_value = None
        self.response.read.return_value = b'{"query":"test","results":[]}'
        tls = patch.object(mwmbl_search.http.client, "HTTPSConnection")
        self.client = tls.start()
        self.addCleanup(tls.stop)
        self.connection = self.client.return_value
        self.connection.getresponse.return_value = self.response

    def test_one_request_has_one_query_and_no_client_credentials(self):
        query = "Déjà vu 雪 & news? + #1"
        self.assertEqual(mwmbl_search.fetch(query)["results"], [])
        self.client.assert_called_once()
        self.assertEqual(self.client.call_args.args, ("api.mwmbl.org",))
        self.connection.request.assert_called_once()
        request = self.connection.request.call_args
        method, path = request.args
        self.assertEqual(method, "GET")
        self.assertEqual(urlsplit(path).path, "/api/v2/search/")
        self.assertEqual(parse_qs(urlsplit(path).query), {"q": [query]})
        self.assertFalse(urlsplit(path).fragment)
        self.assertEqual(set(request.kwargs["headers"]), {"Accept", "User-Agent"})
        self.response.read.assert_called_once_with(mwmbl_search.MAX_RESPONSE + 1)
        self.connection.close.assert_called_once()

    def test_provider_errors_and_redirects_are_final(self):
        for status, reason in ((302, "302"), (400, "fewer"), (429, "limit"), (503, "503")):
            with self.subTest(status=status):
                self.response.status = status
                self.connection.request.reset_mock()
                with self.assertRaisesRegex(research.ResearchError, reason):
                    mwmbl_search.fetch("sample")
                self.connection.request.assert_called_once()
                self.response.read.assert_not_called()

    def test_response_limits_with_and_without_length(self):
        size = mwmbl_search.MAX_RESPONSE
        for header, content in ((str(size + 1), b""), (None, b"x" * (size + 1))):
            with self.subTest(header=header):
                self.response.getheader.return_value = header
                self.response.read.return_value = content
                with self.assertRaisesRegex(research.ResearchError, "size limit"):
                    mwmbl_search.fetch("test")
        self.response.getheader.return_value = str(size)
        self.response.read.return_value = b"{}".ljust(size)
        self.assertEqual(mwmbl_search.fetch("test"), {})

    def test_incomplete_or_invalid_responses_are_rejected(self):
        for body, mime, size in ((b"{}", "text/html", None), (b"\xff", "application/json", None),
                                 (b"{}", "application/json", "432"), (b"{", "application/json", None)):
            with self.subTest(mime=mime, size=size, body=body):
                self.response.read.return_value = body
                self.response.headers.get_content_type.return_value = mime
                self.response.getheader.return_value = size
                with self.assertRaises(ValueError):
                    mwmbl_search.fetch("test")


def item(url="https://example.org/", title="Title", snippet="Summary"):
    return {"url": url, "title": title, "content": snippet, "score": 99}


class ResultTests(unittest.TestCase):
    def convert(self, *rows):
        return mwmbl_search.results({"query": "sample", "results": list(rows)}, "sample")

    def test_plain_excerpts_unique_links_and_order(self):
        body = self.convert(item(title="  Sample\nTitle", snippet=" Text \t 雪 "),
                            item(title="duplicate"), item("http://example.org/"),
                            item("https://example.org/other", snippet=""))
        self.assertEqual(body["results"], [
            {"title": "Sample Title", "snippet": "Text 雪", "source_url": "https://example.org/"},
            {"title": "Title", "snippet": "", "source_url": "https://example.org/other"}])
        self.assertEqual(research.validate_search_results(body), 2)
        self.assertNotIn("findings", body)
        self.assertNotIn("receipt", body)

    def test_bounds_and_empty_results(self):
        body = self.convert(*(item(f"https://example.org/{i}", "雪" * 300, "🌍" * 900) for i in range(15)))
        self.assertEqual(len(body["results"]), 8)
        self.assertEqual(len(body["results"][0]["title"]), 240)
        self.assertEqual(len(body["results"][0]["snippet"]), 600)
        for empty in (self.convert(), self.convert(item("http://example.org/")), self.convert(item(title=" "))):
            self.assertEqual(research.validate_search_results(empty), 0)
            self.assertIn("No usable", empty["limitations"][-1])

    def test_incomplete_pages_and_wrong_query_do_not_become_successes(self):
        for page in (None, [], {}, {"query": "other", "results": []},
                     {"query": "sample", "error": "malformed", "results": []},
                     {"query": "sample", "results": [None]}, {"query": "sample", "results": "none"},
                     {"query": "sample", "results": [item(snippet="\ud800")]}):
            with self.subTest(page=page), self.assertRaises(ValueError):
                mwmbl_search.results(page, "sample")

    def test_only_text_or_missing_excerpt_fields_are_accepted(self):
        for key in ("content", "title"):
            for value in (False, 0, [], {}, ["text"]):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    self.convert({**item(), key: value})
        self.assertEqual(self.convert(item(snippet=None))["results"][0]["snippet"], "")
        self.assertEqual(self.convert(item(title=None))["results"], [])

    def test_receipts_are_specific_to_the_selected_provider(self):
        result = self.convert(item())
        result["receipt"] = research.search_receipt(1)
        self.assertEqual(research_mcp.checked_result(json.dumps(result), "mwmbl"), result)
        with self.assertRaises(ValueError):
            research_mcp.checked_result(json.dumps(result), "codex")
        for name, value in (("provider", "codex"), ("hosted_search_observed", True),
                            ("search_api_observed", 1), ("hosted_search_observed", 0),
                            ("distinct_source_urls", True), ("distinct_source_urls", 2)):
            bad = {**result, "receipt": {**result["receipt"], name: value}}
            with self.subTest(name=name), self.assertRaises(ValueError):
                research_mcp.checked_result(json.dumps(bad), "mwmbl")

    def test_validation_of_normalized_results(self):
        for key, value in (("title", ""), ("title", "t" * 241), ("snippet", None),
                           ("snippet", "s" * 601), ("source_url", "http://example.org/"),
                           ("source_url", "https://example.org/" + "s" * 2048)):
            data = self.convert(item())
            data["results"][0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                research.validate_search_results(data)
        data = self.convert(item())
        data["results"] *= 2
        with self.assertRaises(ValueError):
            research.validate_search_results(data)


FAKE_FETCH = '''
def fetch(query):
    import os, time
    assert "RESEARCH_FIXTURE_MARKER" not in os.environ and "CODEX_HOME" not in os.environ
    if query == "slow":
        time.sleep(20)
    if query == "busy":
        raise research.ResearchError("Mwmbl request limit reached. Wait before trying again.")
    if query == "offline":
        raise OSError("Internal fixture details")
    row = {"url": "https://example.org/", "title": query, "content": "Sample"}
    return {"query": query, "results": [] if query == "empty" else [row, row]}

if __name__ == "__main__":
    sys.exit(main())
'''


def install_fixture(root):
    """Use the real supervisor and parser with only the HTTP transport replaced."""
    source = Path(__file__).resolve().parent
    for name in ("research.py", "research_mcp.py", "win_worker.py"):
        shutil.copyfile(source / name, root / name)
    worker = (source / "mwmbl_search.py").read_text(encoding="utf-8")
    prefix, marker, _ = worker.partition('if __name__ == "__main__":')
    if not marker:
        raise AssertionError("Cannot replace the network transport")
    (root / "mwmbl_search.py").write_text(prefix + FAKE_FETCH, encoding="utf-8")


class AnonymousCliTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()
        self.package = self.root / "Search 雪"
        self.package.mkdir()
        install_fixture(self.package)

    def cli(self, *args, question=b"test"):
        scratch = str(self.scratch)
        env = dict(os.environ, PATH=scratch, TEMP=scratch, TMP=scratch, TMPDIR=scratch,
                   CODEX_HOME=scratch, RESEARCH_FIXTURE_MARKER="test")
        call = subprocess.run([sys.executable, "-I", "-S", str(self.package / "research.py"),
                               "--provider", "mwmbl", *args], input=question, capture_output=True,
                              env=env, cwd=self.root, timeout=30)
        self.assertEqual(list(self.scratch.iterdir()), [])
        return call

    def test_full_call_requires_no_codex_or_schema(self):
        call = self.cli(question=" \tPublic  雪\r\nquestion\n".encode("utf-8-sig"))
        self.assertEqual(call.returncode, 0, call.stderr)
        self.assertEqual(call.stderr, b"")
        data = json.loads(call.stdout)
        self.assertEqual(data["results"][0]["title"], "Public 雪 question")
        self.assertNotIn("findings", data)
        self.assertEqual(data["receipt"], {"provider": "mwmbl", "search_api_observed": True,
                                           "hosted_search_observed": False, "distinct_source_urls": 1})
        self.assertEqual(json.loads(self.cli(question=b"empty").stdout)["receipt"], research.search_receipt(0))

    def test_self_test_without_network_or_worker_path(self):
        call = self.cli("--self-test", question=b"slow")
        self.assertEqual(call.returncode, 0, call.stderr)
        self.assertEqual(json.loads(call.stdout), {"status": "ok", "version": research.VERSION,
                         "provider": "mwmbl", "required_codex": None, "search_performed": False})
        (self.package / "mwmbl_search.py").unlink()
        failure = self.cli("--self-test")
        self.assertEqual(failure.returncode, 1)
        self.assertIn("mwmbl_search.py", json.loads(failure.stderr)["error"])

    def test_provider_failures_do_not_switch_providers_or_expose_diagnostics(self):
        for question, message in ((b"busy", "limit"), (b"offline", "reach Mwmbl")):
            run = self.cli(question=question)
            self.assertEqual(run.returncode, 1)
            self.assertEqual(run.stdout, b"")
            self.assertIn(message, json.loads(run.stderr)["error"])
            self.assertNotIn(b"fixture details", run.stderr)

    def test_anonymous_deadline_releases_directory(self):
        run = self.cli("--timeout", "1", question=b"slow")
        self.assertEqual(run.returncode, 1)
        self.assertEqual(run.stdout, b"")
        self.assertIn("timed out after 1 second.", json.loads(run.stderr)["error"])

    def test_invalid_options_rejected_before_search(self):
        for args in (("--codex", "missing.exe"), ("--timeout", "0"), ("--provider", "unknown")):
            call = self.cli(*args)
            self.assertEqual(call.returncode, 2)
            self.assertEqual(call.stdout, b"")
            self.assertIn(args[0].encode(), call.stderr)

    def test_provider_input_limit_and_utf8(self):
        sample = "🌍" * 512
        payload = sample.encode("utf-8-sig") + b"\r\n"
        self.assertEqual(research.read_question(io.BytesIO(payload), "mwmbl"), sample)
        self.assertEqual(self.cli(question=payload).returncode, 0)
        for payload, message in ((b"a" * 513, "512"), (b"q" * 2401, "512"), (b"\xff", "UTF-8"), (b" ", "512")):
            with self.subTest(size=len(payload)):
                call = self.cli(question=payload)
                self.assertEqual(call.returncode, 1)
                self.assertEqual(call.stdout, b"")
                self.assertIn(message, json.loads(call.stderr)["error"])
