# SPDX-License-Identifier: GPL-2.0-or-later
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import research


class InputTests(unittest.TestCase):
    def test_maximum_question_with_utf8_bom_and_powershell_line_ending(self):
        question = "\U0001f30d" * research.MAX_QUESTION_CHARS
        data = question.encode("utf-8-sig") + b"\r\n"
        self.assertEqual(research.read_question(io.BytesIO(data)), question)

    def test_only_one_pipeline_line_ending_removed(self):
        self.assertEqual(research.read_question(io.BytesIO(b"one\r\ntwo\n\n")), "one\r\ntwo\n")
        self.assertEqual(research.read_question(io.BytesIO(b"one\r")), "one\r")

    def test_bad_questions_return_json_error_without_worker(self):
        for data, expected in (
            (b"\xff", "UTF-8"), (b" \t\r\n", "12000"),
            (b"a" * 12001, "12000"), (b"a" * 60000, "12000"),
        ):
            with self.subTest(expected=expected, length=len(data)):
                run = subprocess.run([sys.executable, research.__file__, "--codex", "unused-worker.exe"],
                                     input=data, capture_output=True, timeout=10)
                self.assertEqual(run.returncode, 1)
                self.assertEqual(run.stdout, b"")
                self.assertIn(expected, json.loads(run.stderr)["error"])


class OptionTests(unittest.TestCase):
    def run_cli(self, *args, data=b"", **env):
        # Keep executable lookup offline even if an invalid option is accepted.
        with tempfile.TemporaryDirectory() as empty:
            return subprocess.run([sys.executable, "-B", research.__file__, *args],
                                  env=dict(os.environ, PATH=empty, **env),
                                  input=data, capture_output=True, timeout=10)

    def test_invalid_timeout_is_a_usage_error(self):
        for value in ("0", "-1", "99999999999999999999999999"):
            with self.subTest(value=value):
                run = self.run_cli("--timeout", value)
                self.assertEqual(run.returncode, 2)
                self.assertEqual(run.stdout, b"")
                self.assertIn(b"--timeout", run.stderr)

    def test_help_and_version_work_without_a_worker(self):
        version = self.run_cli("--version")
        self.assertEqual(version.returncode, 0)
        self.assertEqual(version.stderr, b"")
        self.assertEqual(version.stdout.decode().strip(), f"restricted-web-research {research.VERSION}")
        help_run = self.run_cli("--help")
        self.assertEqual(help_run.returncode, 0)
        self.assertEqual(help_run.stderr, b"")
        self.assertNotIn(b"--worker-session", help_run.stdout)
        for term in (b"stdin", b"UTF-8", b"--self-test", b"180", b"15-second", b"--codex"):
            self.assertIn(term, help_run.stdout)

    def test_self_test_rejects_research_options(self):
        for option in ("--codex=fixture.exe", "--timeout=1"):
            with self.subTest(option=option):
                run = self.run_cli("--self-test", option)
                self.assertEqual(run.returncode, 2)
                self.assertEqual(run.stdout, b"")
                self.assertIn(b"--self-test", run.stderr)

    def test_worker_typo_is_a_usage_error(self):
        for args in (("--worker",), ("--worker", "fixture.exe")):
            with self.subTest(args=args):
                run = self.run_cli(*args)
                self.assertEqual(run.returncode, 2)
                self.assertEqual(run.stdout, b"")
                self.assertIn(b"--codex", run.stderr)
                self.assertIn(b"--worker", run.stderr)
                self.assertNotIn(b"--worker-session", run.stderr)

    def test_redirected_usage_is_utf8_even_with_legacy_pipe_encoding(self):
        for encoding in ("cp1252", "utf-8"):
            with self.subTest(encoding=encoding):
                run = self.run_cli("--timeout=1\u00bd", PYTHONIOENCODING=encoding)
                self.assertEqual(run.returncode, 2)
                self.assertEqual(run.stdout, b"")
                usage = run.stderr.decode("utf-8")
                self.assertIn("--timeout", usage)
                self.assertIn("1\u00bd", usage)

    def test_dash_prefixed_binary_reaches_lookup_for_short_and_long_questions(self):
        for size in (1, research.MAX_QUESTION_CHARS):
            with self.subTest(size=size):
                run = self.run_cli("--codex=-absent.exe", data=b"q" * size)
                self.assertEqual(run.returncode, 1)
                self.assertEqual(run.stdout, b"")
                error = json.loads(run.stderr)
                self.assertEqual(set(error), {"error"})
                self.assertIn("--codex", error["error"])


@unittest.skipUnless(os.name == "nt", "Windows executable lookup")
class BinaryLookupTests(unittest.TestCase):
    def test_bare_name_searches_absolute_path_entries_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            trusted = root / "trusted folder"
            trusted.mkdir()
            for worker in (root / "fixture.exe", trusted / "fixture.exe"):
                worker.touch()  # Only the paths are inspected.
            previous = Path.cwd()
            try:
                os.chdir(root)
                with patch.dict(os.environ, {"PATH": os.pathsep.join(("", ".", f'"{trusted}"'))}):
                    self.assertEqual(research.resolve_executable("fixture.exe"), str(trusted / "fixture.exe"))
                with patch.dict(os.environ, {"PATH": "."}):
                    with self.assertRaises(research.ResearchError):
                        research.resolve_executable("fixture.exe")
                    self.assertEqual(research.resolve_executable(str(trusted / "fixture.exe")),
                                     str(trusted / "fixture.exe"))
            finally:
                os.chdir(previous)


class ProfileTests(unittest.TestCase):
    def test_command_requests_documented_restrictions_and_stdin(self):
        args = research.command("trusted.exe", "scratch")
        settings = {args[i + 1] for i, arg in enumerate(args) if arg == "-c"}
        disabled = {args[i + 1] for i, arg in enumerate(args) if arg == "--disable"}
        self.assertEqual(args[:2], ["trusted.exe", "exec"])
        self.assertEqual(args[-1], "-")
        self.assertEqual(args[args.index("--cd") + 1], "scratch")
        self.assertTrue({"--ephemeral", "--strict-config", "--ignore-user-config", "--ignore-rules"} <= set(args))
        self.assertEqual("windows.sandbox=mxc" in settings, sys.platform == "win32")
        self.assertTrue({"default_permissions=research",
                         "permissions.research.filesystem={':minimal'='read'}",
                         "permissions.research.network.enabled=false", "web_search=live", "approval_policy=never",
                         "project_doc_max_bytes=0", "mcp_servers={}", "mcp_servers.node_repl.enabled=false"} <= settings)
        self.assertTrue({"apps", "plugins", "hooks", "browser_use", "computer_use", "multi_agent",
                         "multi_agent_v2", "unified_exec", "shell_tool", "request_permissions_tool"} <= disabled)
        self.assertIn("skip_host_skill_discovery", args)
