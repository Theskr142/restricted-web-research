# SPDX-License-Identifier: GPL-2.0-or-later
"""Run the documented Python caller against a local stand-in for research.py."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class ReadmeExampleTests(unittest.TestCase):
    def run_example(self, question, status=0, provider="mwmbl"):
        readme = Path(__file__).with_name("README.md").read_text(encoding="utf-8")
        example = readme.split("```python\n", 1)[1].split("```", 1)[0]
        if provider == "codex":
            example = example.replace('"mwmbl"', '"codex"')
        # The example runs in a new directory with only a fake CLI on hand.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "research.py").write_text(
                "import json, sys\n"
                f"assert sys.argv[1:] == ['--provider', {provider!r}]\n"
                "raw = sys.stdin.buffer.read()\n"
                "limit = 512 if sys.argv[2] == 'mwmbl' else 12000\n"
                "assert 1 <= len(raw.decode('utf-8')) <= limit\n"
                f"if {status}:\n"
                "    sys.stderr.buffer.write('Usage: 1\\u00bd'.encode('utf-8'))\n"
                f"    sys.exit({status})\n"
                "print(json.dumps({'received': raw.decode('utf-8')}))\n",
                encoding="utf-8")
            script = ("import sys\nquestion = sys.stdin.buffer.read().decode('utf-8')\n"
                      + example + "\nprint(json.dumps(answer))\n")
            return subprocess.run(
                [sys.executable, "-I", "-X", "utf8", "-c", script],
                input=question.encode("utf-8"), cwd=root, env=dict(os.environ, PATH=tmp),
                timeout=10, capture_output=True)

    def test_example_preserves_multiline_questions(self):
        for provider, limit in (("mwmbl", 512), ("codex", 12000)):
            for question in ("a" * (limit - 2) + "\nb", "a\r\nb", "雪\n🌍\r\né"):
                with self.subTest(provider=provider, length=len(question)):
                    run = self.run_example(question, provider=provider)
                    self.assertEqual(run.returncode, 0, run.stderr)
                    self.assertEqual(run.stderr, b"")
                    self.assertEqual(json.loads(run.stdout), {"received": question})

    def test_example_reports_non_ascii_usage_instead_of_parsing_empty_stdout(self):
        run = self.run_example("Q", status=2)
        self.assertNotEqual(run.returncode, 0)
        self.assertEqual(run.stdout, b"")
        self.assertIn("RuntimeError: Usage: 1½", run.stderr.decode("utf-8"))
