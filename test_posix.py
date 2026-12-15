# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline Linux and macOS tests with an executable stand-in for Codex."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

import research
from test_research import stream


FIXTURE = """\
import fcntl, os, sys, time
from pathlib import Path

root = Path(__file__).parent
assert sys.argv[1] == "exec" and sys.argv[-1] == "-"
assert not any(arg.startswith("windows.") for arg in sys.argv)
assert Path(sys.argv[sys.argv.index("--cd") + 1]).resolve() == Path.cwd()
assert Path(sys.argv[sys.argv.index("--output-schema") + 1]).is_file()
(root / "payload").write_bytes(sys.stdin.buffer.read())
if (root / "wait").exists() or (root / "leave-child").exists():
    child = os.fork()
    if child == 0:
        with (root / "held").open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            (root / "ready").touch()
            time.sleep(60)
        os._exit(0)
    if (root / "wait").exists():
        os.waitpid(child, 0)
    while not (root / "ready").exists():
        time.sleep(0.01)
sys.stdout.buffer.write((root / "events").read_bytes())
"""


@unittest.skipUnless(sys.platform in ("linux", "darwin"), "Linux and macOS worker lifecycle")
class PosixWorkerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()
        self.worker = self.root / "Tools 雪" / "codex"
        self.worker.parent.mkdir()
        fixture = self.root / "fixture.py"
        fixture.write_text(FIXTURE, encoding="utf-8")
        # A direct Python shebang breaks if the interpreter's path contains spaces.
        self.worker.write_text(
            '#!/bin/sh\n'
            'if [ "$1" = "--version" ]; then printf "%s\\n" "$FIXTURE_VERSION"; exit 0; fi\n'
            'exec "$FIXTURE_PYTHON" -I -S "$FIXTURE_FILE" "$@"\n', encoding="utf-8")
        self.worker.chmod(0o700)
        self.env = dict(os.environ, PATH=str(self.worker.parent), TMPDIR=str(self.scratch),
                        FIXTURE_PYTHON=sys.executable, FIXTURE_FILE=str(fixture),
                        FIXTURE_VERSION=research.TESTED_VERSION)
        self.cli = [sys.executable, "-I", str(Path(research.__file__).resolve())]

    def test_default_lookup_and_explicit_path(self):
        question = "雪\nsecond line\r\n🌍"
        answer = {"findings": [{"fact": "Example", "source_url": "https://example.org/"}], "limitations": []}
        (self.root / "events").write_bytes(stream(answer).encode())
        for args in ([], ["--codex", str(self.worker)]):
            with self.subTest(args=args):
                run = subprocess.run(self.cli + args, cwd=self.root, env=self.env, timeout=35,
                                     input=question.encode("utf-8-sig") + b"\r\n", capture_output=True)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual(run.stderr, b"")
                self.assertEqual((self.root / "payload").read_bytes(), (research.PROMPT + question).encode())
                receipt = {"hosted_search_observed": True, "distinct_source_urls": 1}
                self.assertEqual(json.loads(run.stdout), {**answer, "receipt": receipt})
                self.assertEqual(list(self.scratch.iterdir()), [])

    def test_lookup_requires_execute_permission(self):
        self.worker.chmod(0o600)
        with self.assertRaises(research.ResearchError):
            research.resolve_executable(str(self.worker))

    def assert_worker_released(self):
        import fcntl
        # The kernel releases the descendant's lock on exit, even if its PID
        # remains visible while the host waits to reap it.
        self.assertTrue((self.root / "ready").is_file())
        with (self.root / "held").open("r+") as handle:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    pass
                else:
                    if not any(self.scratch.iterdir()):
                        return
                time.sleep(0.02)
        self.fail("Worker descendant or temporary directory outlived the session")

    def test_timeout_releases_worker_group_and_pipes(self):
        (self.root / "wait").touch()
        run = subprocess.run(self.cli + ["--timeout", "5"], cwd=self.root, env=self.env,
                             capture_output=True, input=b"Fixture question\n", timeout=35)
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertEqual(run.stdout, b"")
        self.assertIn("Research timed out", json.loads(run.stderr)["error"])
        self.assert_worker_released()

    def test_worker_exit_does_not_wait_for_a_child_holding_output_pipes(self):
        (self.root / "leave-child").touch()
        (self.root / "events").write_bytes(stream({"findings": [], "limitations": []}).encode())
        run = subprocess.run(self.cli, cwd=self.root, env=self.env, capture_output=True,
                             input=b"Fixture question\n", timeout=35)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)["receipt"]["distinct_source_urls"], 0)
        self.assert_worker_released()

    def test_caller_exit_releases_worker_group_and_directory(self):
        (self.root / "wait").touch()
        errors = self.root / "errors"
        with errors.open("wb") as log, subprocess.Popen(
                self.cli, cwd=self.root, env=self.env, stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=log) as cli:
            try:
                cli.stdin.write(b"Fixture question\n")
                cli.stdin.close()
                deadline = time.monotonic() + 30
                while not (self.root / "ready").exists() and cli.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.02)
                if not (self.root / "ready").is_file():
                    self.fail(f"Worker did not become ready. Exit {cli.poll()}, "
                              f"input delivered {(self.root / 'payload').exists()}, stderr {errors.read_bytes()!r}")
                self.assertTrue(any(self.scratch.iterdir()))
            finally:
                cli.kill()
                cli.wait(timeout=5)
        self.assert_worker_released()
