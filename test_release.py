# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the portable distribution without an account or a Codex executable."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import build_release
import research


class ReleaseTests(unittest.TestCase):
    def test_reproducible_archive_and_checksum(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive, checksum = build_release.build(root / "first")
            with ZipFile(archive) as bundle:
                self.assertIsNone(bundle.testzip())
                names = [f"{build_release.NAME}/{name}" for name in build_release.FILES]
                self.assertEqual(bundle.namelist(), names)
                for name in ("research.py", "win_worker.py", "result.schema.json", "LICENSE", "README.md",
                             "research_mcp.py", "requirements-mcp.txt", "MCP.md", "test_posix.py", "test_mcp.py",
                             "mwmbl_search.py", "test_mwmbl.py", "page_reader.py", "test_page_reader.py",
                             "browser_app.py", "BROWSER.md", "browser_dom.js", "browser_chromium.py",
                             "browser_worker.py", "browser_guest.py", "browser_vm.py", "browser_qemu.py",
                             "browser_pdf.py", "browser_fetch.py", "setup_browser.py",
                             "test_browser_vm.py", "test_setup_browser.py", "test_browser_worker.py",
                             "test_interactive.py", "test_browser_dom.py", "test_browser_mcp.py"):
                    self.assertIn(name, build_release.FILES)
                self.assertEqual(len(names), len(set(names)))
                self.assertFalse(any(Path(filename).parent != Path(".") or filename.startswith(".")
                                     for filename in build_release.FILES))
            digest = sha256(archive.read_bytes()).hexdigest()
            self.assertEqual(checksum.read_text(encoding="ascii"), f"{digest}  {archive.name}\n")

            # A different checkout may have different line endings and extra files.
            other = root / "source"
            other.mkdir()
            for name in build_release.FILES:
                text = (build_release.ROOT / name).read_text(encoding="utf-8")
                (other / name).write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
            (other / "unlisted.txt").write_text("do not distribute", encoding="utf-8")
            with patch.object(build_release, "ROOT", other):
                second, _ = build_release.build(root / "second")
            self.assertEqual(archive.read_bytes(), second.read_bytes())

    def test_missing_source_keeps_previous_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive, checksum = build_release.build(root)
            original = archive.read_bytes(), checksum.read_bytes()
            with patch.object(build_release, "ROOT", root), self.assertRaises(FileNotFoundError):
                build_release.build(root)
            self.assertEqual((archive.read_bytes(), checksum.read_bytes()), original)

    def test_locked_checksum_does_not_leave_a_mismatched_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive, checksum = build_release.build(root)
            original = archive.read_bytes(), checksum.read_bytes()
            replace = Path.replace

            def locked(source, target):
                if target == checksum:
                    raise PermissionError("Checksum in use")
                return replace(source, target)

            # A different payload makes a failed rollback observable.
            with patch.object(build_release, "FILES", ("LICENSE",)), patch.object(Path, "replace", locked):
                with self.assertRaises(PermissionError):
                    build_release.build(root)
            self.assertEqual((archive.read_bytes(), checksum.read_bytes()), original)

    def test_existing_directory_at_the_archive_path_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / f"{build_release.NAME}.zip"
            folder.mkdir()
            marker = folder / "keep.txt"
            marker.write_bytes(b"fixture")
            with self.assertRaises(OSError):
                build_release.build(root)
            self.assertEqual(marker.read_bytes(), b"fixture")


@unittest.skipUnless(sys.platform in ("win32", "linux", "darwin"), "Supported installation")
class PortableTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        archive, _ = build_release.build(self.root)
        install = self.root / "Portable 雪"
        with ZipFile(archive) as bundle:
            bundle.extractall(install)
        self.package = install / build_release.NAME
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()

    def run_check(self):
        scratch = str(self.scratch)
        env = dict(os.environ, PATH=scratch, TEMP=scratch, TMP=scratch, TMPDIR=scratch)
        run = subprocess.run([sys.executable, "-I", str(self.package / "research.py"), "--self-test"],
                             cwd=self.root, env=env, stdin=subprocess.DEVNULL,
                             capture_output=True, timeout=25)
        self.assertEqual(list(self.scratch.iterdir()), [])
        return run

    def test_extracted_copy_checks_itself_offline_from_another_directory(self):
        run = self.run_check()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stderr, b"")
        self.assertEqual(json.loads(run.stdout), {
            "status": "ok", "version": research.VERSION, "required_codex": research.TESTED_VERSION,
            "search_performed": False,
        })

    def test_incomplete_installation_names_the_file(self):
        cases = [("result.schema.json", None), ("result.schema.json", b"{}"), ("result.schema.json", b"invalid")]
        if sys.platform == "win32":
            cases.append(("win_worker.py", None))
        for filename, contents in cases:
            with self.subTest(filename=filename, contents=contents):
                path = self.package / filename
                original = path.read_bytes()
                if contents is None:
                    path.unlink()
                else:
                    path.write_bytes(contents)
                try:
                    run = self.run_check()
                    self.assertEqual(run.returncode, 1)
                    self.assertEqual(run.stdout, b"")
                    self.assertIn(filename, json.loads(run.stderr)["error"])
                finally:
                    path.write_bytes(original)

    def test_browser_is_optional_and_offers_setup_in_a_fresh_copy(self):
        run = subprocess.run([sys.executable, "-I", str(self.package / "research.py"), "--browse", "--self-test"],
                             cwd=self.root, stdin=subprocess.DEVNULL, capture_output=True, timeout=25)
        self.assertEqual((run.returncode, run.stdout), (1, b""))
        self.assertIn("setup_browser.py", json.loads(run.stderr)["error"])
        self.assertFalse((self.package / ".browser-runtime").exists())
        self.assertEqual(self.run_check().returncode, 0)

    def test_incompatible_nested_schema_is_reported_before_a_worker_runs(self):
        path = self.package / "result.schema.json"
        original = path.read_bytes()
        for field in ("source_url", "required", "additionalProperties", "limitations"):
            with self.subTest(field=field):
                schema = json.loads(original)
                props = schema["properties"]
                finding = props["findings"]["items"]
                if field == "source_url":
                    finding["properties"]["source_url"]["type"] = "number"
                elif field == "limitations":
                    props["limitations"]["items"]["type"] = "integer"
                elif field == "required":
                    del finding["required"]
                else:
                    finding["additionalProperties"] = True
                path.write_text(json.dumps(schema), encoding="utf-8")
                with patch.object(research, "SCHEMA", path), patch.object(research, "run_worker") as worker:
                    with self.assertRaisesRegex(research.ResearchError, "result.schema.json"):
                        research.self_test()
                    worker.assert_not_called()
