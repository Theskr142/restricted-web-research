# SPDX-License-Identifier: GPL-2.0-or-later
import json
import subprocess
from pathlib import Path
import sys
import unittest

import research


def stream(answer, search=True, finished=True):
    events = [{"type": "turn.started"}]
    if search:
        events.append({"type": "item.completed", "item": {"type": "web_search"}})
    events.append({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(answer)}})
    if finished:
        events.append({"type": "turn.completed"})
    return "\n".join(map(json.dumps, events))


class ResearchTests(unittest.TestCase):
    def setUp(self):
        self.answer = {"findings": [{"fact": "Example", "source_url": "https://example.org/"}],
                       "limitations": []}

    def test_receipt_counts_unique_urls(self):
        self.answer["findings"] *= 2
        receipt = research.result(stream(self.answer))["receipt"]
        self.assertEqual(receipt, {"hosted_search_observed": True, "distinct_source_urls": 1})

    def test_model_cannot_supply_its_own_receipt(self):
        self.answer["receipt"] = {"hosted_search_observed": True}
        with self.assertRaises(research.ResearchError):
            research.result(stream(self.answer))

    def test_no_search_or_no_completion(self):
        for search, finished in [(False, True), (True, False)]:
            with self.assertRaises(research.ResearchError):
                research.result(stream(self.answer, search, finished))

    def test_unexpected_tool_activity(self):
        event = {"type": "item.started", "item": {"type": "command_execution"}}
        with self.assertRaises(research.ResearchError):
            research.result(json.dumps(event) + "\n" + stream(self.answer))

    def test_recoverable_diagnostic_before_successful_search(self):
        event = {"type": "item.completed", "item": {"type": "error", "message": "diagnostic"}}
        data = research.result(json.dumps(event) + "\n" + stream(self.answer))
        self.assertNotIn("diagnostic", json.dumps(data))

    def test_malformed_outputs(self):
        for body in ("not-json", {}, {"findings": [], "limitations": "oops"}, None):
            with self.assertRaises(research.ResearchError):
                research.result(stream(body))

    def test_answer_text_round_trips_as_utf8(self):
        self.answer["findings"][0]["fact"] = "🌍"
        self.answer["limitations"] = ["雪\u2028é"]
        answer = research.result(stream(self.answer))
        self.assertEqual(answer["findings"], self.answer["findings"])
        self.assertEqual(answer["limitations"], self.answer["limitations"])
        for field in ("fact", "source_url", "limitations"):
            with self.subTest(field=field):
                row = self.answer["findings"][0].copy()
                data = {"findings": [row], "limitations": []}
                if field == "limitations":
                    data[field].append("\udf0d")
                else:
                    row[field] += "\ud83c"
                with self.assertRaises(research.ResearchError):
                    research.result(stream(data))

    def test_invalid_links(self):
        for url in ("file:///sample", "http://example.org/", "https://localhost/",
                    "https://127.0.0.1/", "https://name:pwd@example.org/"):
            self.answer["findings"][0]["source_url"] = url
            with self.assertRaises(research.ResearchError):
                research.result(stream(self.answer))

    def test_error_hides_private_diagnostics(self):
        text = research.failure("401 Unauthorized, token_expired (private diagnostic)")
        self.assertIn("Authentication", text)
        self.assertNotIn("private diagnostic", text)

    def test_cli_failure_does_not_emit_findings(self):
        run = subprocess.run([sys.executable, str(Path(research.__file__)), "--codex",
                              "missing-worker-for-test.exe"], input=b"public question", capture_output=True)
        self.assertNotEqual(run.returncode, 0)
        self.assertEqual(run.stdout, b"")
        self.assertIn("error", json.loads(run.stderr))


if __name__ == "__main__":
    unittest.main()
