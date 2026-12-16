# SPDX-License-Identifier: GPL-2.0-or-later
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import research


@unittest.skipUnless(sys.platform in ("win32", "linux", "darwin"), "Supported worker lifecycle")
class WorkerTests(unittest.TestCase):
    def run_script(self, code, directory, timeout=5, payload=None):
        return research.run_worker([sys.executable, "-I", "-c", code],
                                   directory, timeout, payload)

    def test_binary_pipes_and_exit_code(self):
        code = ("import sys; sys.stdout.buffer.write(sys.stdin.buffer.read()); "
                "sys.stderr.buffer.write(b'diagnostic'); sys.exit(3)")
        with tempfile.TemporaryDirectory() as directory:
            run = self.run_script(code, directory, payload="é雪".encode())
        self.assertEqual(run.stdout, "é雪".encode())
        self.assertEqual(run.stderr, b"diagnostic")
        self.assertEqual(run.returncode, 3)

    def test_timeout_covers_blocked_input(self):
        code = "import time; time.sleep(10)"
        with tempfile.TemporaryDirectory() as directory:
            start = time.monotonic()
            with self.assertRaises(subprocess.TimeoutExpired):
                self.run_script(code, directory, timeout=1, payload=b"x" * 48000)
            self.assertLess(time.monotonic() - start, 6)

    @unittest.skipUnless(sys.platform == "win32", "Windows Job Object")
    def test_killing_cli_releases_worker_tree_and_workspace(self):
        # Copy the entry point. The shim routes its native executable call to
        # a Python fixture inside the real Windows Job Object.
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            script = Path(research.__file__).resolve()
            shutil.copyfile(script, root / script.name)
            shutil.copyfile(research.SCHEMA, root / research.SCHEMA.name)
            supervisor = script.with_name("win_worker.py")
            fixture = root / "fixture.py"
            held = ("import os, time; from pathlib import Path; "
                    "f = open('held', 'wb'); Path(os.environ['READY']).touch(); time.sleep(15)")
            fixture.write_text(
                "import subprocess, sys, time\n"
                "if sys.argv[1:] == ['--version']:\n"
                f"    print({research.TESTED_VERSION!r})\nelse:\n"
                f"    subprocess.run([sys.executable, '-I', '-c', {held!r}])\n", encoding="utf-8")
            (root / "win_worker.py").write_text(
                "import runpy, sys\n"
                f"sys.argv[1:] = [sys.executable, '-I', {str(fixture)!r}, *sys.argv[2:]]\n"
                f"runpy.run_path({str(supervisor)!r}, run_name='__main__')\n", encoding="utf-8")
            ready = root / "ready"
            scratch = root / "scratch"
            scratch.mkdir()
            env = dict(os.environ, TMP=str(scratch), TEMP=str(scratch), TMPDIR=str(scratch), READY=str(ready))
            with subprocess.Popen([sys.executable, "-I", str(root / script.name), "--codex", sys.executable],
                                  env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) as cli:
                try:
                    cli.stdin.write(b"Public fixture question.\n")
                    cli.stdin.close()
                    deadline = time.monotonic() + 10
                    while not ready.exists() and cli.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue(ready.exists(), "fixture did not acquire its workspace")
                    self.assertEqual(len(list(scratch.glob("public-research-*/held"))), 1)
                finally:
                    cli.kill()
                    cli.wait(timeout=5)
                deadline = time.monotonic() + 6
                while any(scratch.iterdir()) and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual(list(scratch.iterdir()), [])

    @unittest.skipUnless(sys.platform == "win32", "Windows Job Object")
    def test_descendant_cannot_hold_temp_directory_or_pipes(self):
        # The child keeps a file and both output pipes open. It signals readiness
        # before its parent chooses to exit normally or to wait for a timeout.
        child = ("from pathlib import Path; import time; "
                 "f = open('held', 'wb'); Path('ready').touch(); time.sleep(12)")
        worker = (
            "from pathlib import Path\nimport subprocess, sys, time\n"
            f"subprocess.Popen([sys.executable, '-I', '-c', {child!r}], "
            "stdout=sys.stdout, stderr=sys.stderr)\n"
            "while not Path('ready').exists(): time.sleep(0.01)\n"
        )
        for should_timeout in (False, True):
            with self.subTest(timeout=should_timeout), tempfile.TemporaryDirectory() as directory:
                start = time.monotonic()
                if should_timeout:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        self.run_script(worker + "time.sleep(12)", directory, timeout=2)
                else:
                    run = self.run_script(worker, directory)
                    self.assertEqual(run.returncode, 0)
                self.assertTrue(Path(directory, "ready").is_file())
                self.assertLess(time.monotonic() - start, 6)
                # Windows refuses to unlink this file while the fixture holds it.
                Path(directory, "held").unlink()

    def test_oversize_stdout_and_stderr_stop_the_worker(self):
        for pipe in ("stdout", "stderr"):
            with self.subTest(pipe=pipe), tempfile.TemporaryDirectory() as directory:
                code = (f"import sys, time; sys.{pipe}.buffer.write(b'x' * 65536); "
                        f"sys.{pipe}.buffer.flush(); time.sleep(10)")
                with patch.object(research, "MAX_WORKER_STDOUT", 16384), \
                     patch.object(research, "MAX_WORKER_STDERR", 16384):
                    with self.assertRaisesRegex(research.ResearchError, "size limit"):
                        self.run_script(code, directory)

    def test_version_failure_is_distinct_from_version_mismatch(self):
        for status, version, reason in ((1, b"", "version check failed"),
                                        (0, b"other release", "Unsupported")):
            with self.subTest(status=status):
                response = subprocess.CompletedProcess([], status, version, b"private marker")
                with patch.object(research, "run_worker", return_value=response) as run:
                    with self.assertRaisesRegex(research.ResearchError, reason):
                        research.research("Public question", sys.executable, 5)
                self.assertEqual(run.call_count, 1)
                self.assertFalse(Path(run.call_args.args[1]).exists())

    def test_deadlines_are_independent_and_name_the_failed_step(self):
        version = subprocess.CompletedProcess([], 0, research.TESTED_VERSION.encode(), b"")
        for responses, expected, deadlines in (
            ([subprocess.TimeoutExpired([], 15)], "version check timed out after 15 seconds", [15]),
            ([version, subprocess.TimeoutExpired([], 1)], "Research timed out after 1 second\\.", [15, 1]),
        ):
            with self.subTest(expected=expected), patch.object(research, "run_worker", side_effect=responses) as run:
                with self.assertRaisesRegex(research.ResearchError, expected):
                    research.research("Public question", sys.executable, 1)
                self.assertEqual([call.args[2] for call in run.call_args_list], deadlines)
                self.assertFalse(Path(run.call_args.args[1]).exists())

    def test_invalid_utf8_worker_stdout_fails_and_removes_directory(self):
        version = subprocess.CompletedProcess([], 0, research.TESTED_VERSION.encode(), b"")
        output = subprocess.CompletedProcess([], 0, b"invalid \xff", b"private marker")
        with patch.object(research, "run_worker", side_effect=[version, output]) as run:
            with self.assertRaisesRegex(research.ResearchError, "valid UTF-8"):
                research.research("Public question", sys.executable, 5)
        self.assertFalse(Path(run.call_args.args[1]).exists())

    def test_rate_response_does_not_match_a_longer_number(self):
        self.assertIn("rate or usage", research.failure("HTTP status 429"))
        self.assertNotIn("rate or usage", research.failure("process 14290 failed"))

    def test_diagnostics_use_error_events_and_ignore_answer_text(self):
        message = b'{"type":"item.completed","item":{"type":"agent_message","text":"HTTP status 429"}}'
        run = subprocess.CompletedProcess([], 1, message, b"")
        self.assertIn("Codex failed", research.failed_worker_message(run))
        run.stdout += b'\n{"type":"turn.failed","error":{"message":"401 Unauthorized fixture marker"}}'
        self.assertIn("Authentication", research.failed_worker_message(run))
        self.assertNotIn("fixture marker", research.failed_worker_message(run))


if __name__ == "__main__":
    unittest.main()
