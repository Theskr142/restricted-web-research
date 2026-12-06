# SPDX-License-Identifier: GPL-2.0-or-later
import json
import unittest

import research


class ReceiptContractTests(unittest.TestCase):
    start = {"type": "turn.started"}
    finish = {"type": "turn.completed"}
    search = {"type": "item.completed", "item": {"type": "web_search"}}
    answer = {"findings": [], "limitations": []}

    def message(self, answer):
        return {"type": "item.completed", "item": {
            "type": "agent_message", "text": json.dumps(answer, ensure_ascii=False),
        }}

    def parse(self, *events):
        return research.result("\r\n".join(json.dumps(e, ensure_ascii=False) for e in events))

    def test_evidence_must_belong_to_one_completed_turn(self):
        message = self.message(self.answer)
        for events in (
            [self.start, self.search, self.finish, self.start, message, self.finish],
            [self.search, self.start, message, self.finish],
            [self.start, self.search, self.finish, message],
            [self.start, message, self.search, self.finish],
            [self.start, self.search, message, self.search, self.finish],
            [self.start, self.search, message, self.finish, {"type": "turn.failed"}],
            [self.start, {"type": "item.started", "item": {"type": "web_search"}}, message, self.finish],
        ):
            with self.subTest(events=events), self.assertRaises(research.ResearchError):
                self.parse(*events)

    def test_empty_findings_and_recoverable_diagnostic(self):
        data = self.parse({"type": "thread.started"}, self.start, {"type": "error", "message": "retry"},
                          self.search, self.message(self.answer), self.finish)
        self.assertEqual(data, {**self.answer, "receipt": {"hosted_search_observed": True,
                                                         "distinct_source_urls": 0}})

    def test_diagnostics_after_completion_invalidate_receipt(self):
        for event in ({"type": "error", "message": "worker stopped"},
                      {"type": "item.completed", "item": {"type": "error"}}):
            with self.subTest(event=event), self.assertRaisesRegex(research.ResearchError, "after turn completion"):
                self.parse(self.start, self.search, self.message(self.answer), self.finish, event)

    def test_final_message_after_last_search(self):
        answer = {"findings": [], "limitations": ["A source used a Unicode line separator\u2028here."]}
        data = self.parse(self.start, self.search, self.message(self.answer), self.search,
                          self.message(answer), self.finish)
        self.assertEqual(data["limitations"], answer["limitations"])

    def test_unrecognized_event_type_fails_closed(self):
        with self.assertRaises(research.ResearchError):
            self.parse(self.start, self.search, {"type": "unknown"}, self.message(self.answer), self.finish)


class CitationFormatTests(unittest.TestCase):
    def test_valid_authorities(self):
        for url in ("https://example.org./", "https://example.org:8443/path",
                    "https://bücher.example/source", "https://[2606:4700:4700::1111]:443/"):
            with self.subTest(url=url):
                research.citation(url)

    def test_malformed_or_nonpublic_authorities(self):
        for url in ("https://example.org:notes/", "https://example.org:99999/", "https://example.org:/",
                    "https://example..org/", "https://example-.org/", "https://example.org../",
                    "https://[::1]/", "https://[ff02::1]/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                research.citation(url)


if __name__ == "__main__":
    unittest.main()
