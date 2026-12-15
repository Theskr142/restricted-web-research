# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline Windows CLI tests, including both session and supervisor processes."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import research


@unittest.skipUnless(sys.platform == "win32", "Windows CLI integration")
class WindowsCliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()
        tools = self.root / "Tools 雪"
        tools.mkdir()
        self.binary = tools / "-fixture.exe"
        self.binary.touch()  # Only used for executable lookup.
        source = Path(research.__file__).resolve()
        self.cli = self.root / "research.py"
        shutil.copyfile(source, self.cli)
        shutil.copyfile(source.with_name("result.schema.json"), self.root / "result.schema.json")
        shutil.copyfile(source.with_name("win_worker.py"), self.root / "supervisor.py")

        # Only replace the native executable. Run the real supervisor and both
        # worker invocations with the same pipes and job as a normal CLI call.
        (self.root / "win_worker.py").write_text(
            "import runpy, sys\n"
            "from pathlib import Path\n"
            "root = Path(__file__).parent\n"
            f"assert Path(sys.argv[1]) == Path({str(self.binary)!r})\n"
            "sys.argv[1:] = [sys.executable, '-I', str(root / 'fixture.py'), *sys.argv[2:]]\n"
            "runpy.run_path(str(root / 'supervisor.py'), run_name='__main__')\n", encoding="utf-8")
        (self.root / "fixture.py").write_text(
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "root = Path(__file__).parent\n"
            "if sys.argv[1:] == ['--version']:\n"
            f"    print({research.TESTED_VERSION!r})\n"
            "else:\n"
            "    assert sys.argv[1] == 'exec' and sys.argv[-1] == '-'\n"
            "    schema = Path(sys.argv[sys.argv.index('--output-schema') + 1])\n"
            "    assert schema == root / 'result.schema.json'\n"
            "    spec = json.loads(schema.read_bytes())\n"
            "    assert set(spec['required']) == set(spec['properties']) == {'findings', 'limitations'}\n"
            "    (root / 'payload').write_bytes(sys.stdin.buffer.read())\n"
            "    sys.stdout.buffer.write((root / 'events.jsonl').read_bytes())\n"
            "    print('fixture diagnostic', file=sys.stderr)\n"
            "    sys.exit(int(os.environ['FIXTURE_STATUS']))\n", encoding="utf-8")

        self.answer = {
            "findings": [
                {"fact": "First 🌍", "source_url": "https://example.org/a"},
                {"fact": "Second", "source_url": "https://example.org/a"},
                {"fact": "Third", "source_url": "https://example.org/a#detail"},
            ],
            "limitations": ["Fixture only\u2028雪"],
        }
        events = [
            {"type": "thread.started", "thread_id": "fixture"},
            {"type": "turn.started"},
            {"type": "item.started", "item": {"type": "web_search", "id": "search"}},
            {"type": "item.completed", "item": {"type": "web_search", "id": "search"}},
            {"type": "item.completed", "item": {"type": "agent_message", "id": "answer",
                                               "text": json.dumps(self.answer, ensure_ascii=False)}},
            {"type": "turn.completed"},
        ]
        wire = "".join(json.dumps(event, ensure_ascii=False) + "\r\n" for event in events)
        (self.root / "events.jsonl").write_bytes(wire.encode("utf-8"))

    def run_cli(self, question, binary, status=0):
        scratch = str(self.scratch)
        env = dict(os.environ, PATH=str(self.binary.parent), TEMP=scratch, TMP=scratch,
                   TMPDIR=scratch, FIXTURE_STATUS=str(status))
        run = subprocess.run([sys.executable, "-I", str(self.cli), f"--codex={binary}"],
                             input=question.encode("utf-8-sig") + b"\r\n", capture_output=True,
                             cwd=self.root, env=env, timeout=15)
        self.assertEqual(run.returncode, 1 if status else 0, run.stderr)
        self.assertEqual((self.root / "payload").read_bytes(), (research.PROMPT + question).encode("utf-8"))
        self.assertEqual(list(self.scratch.iterdir()), [])
        return run

    def test_full_length_multiline_questions_and_receipt(self):
        for question, binary in (("a" * 11998 + "\nb", self.binary.name),
                                 ("é雪\r\n?".rjust(12000, "🌍"), self.binary)):
            with self.subTest(binary=binary):
                run = self.run_cli(question, binary)
                self.assertEqual(run.stderr, b"")
                self.assertEqual(len(run.stdout.splitlines()), 1)
                receipt = {"hosted_search_observed": True, "distinct_source_urls": 2}
                self.assertEqual(json.loads(run.stdout), {**self.answer, "receipt": receipt})

    def test_failed_worker_with_valid_answer_only_returns_json_error(self):
        run = self.run_cli("Fixture question", self.binary, status=7)
        self.assertEqual(run.stdout, b"")
        error = json.loads(run.stderr)
        self.assertEqual(set(error), {"error"})
        self.assertTrue(error["error"].strip())
        self.assertNotIn(b"fixture diagnostic", run.stderr)
