# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline portable QEMU setup tests. All transfers and processes are simulated."""
from contextlib import ExitStack
import hashlib
import http.client
from io import BytesIO
import os
from pathlib import Path
import stat
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.request import Request

import browser_qemu as qemu


TOOLS = {"7z.exe": b"extractor", "7z.dll": b"codec"}
RUNTIME = {"qemu-system-x86_64.exe": b"emulator", "support.dll": b"library",
           "share/bios.bin": b"firmware"}


def fingerprint(files):
    return hashlib.sha256(b"".join(
        name.encode() + b"\0" + hashlib.sha256(files[name]).digest() for name in sorted(files)
    )).hexdigest()


def write_files(folder, files):
    for name, data in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


class PortableQemuTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.parent = Path(stack.enter_context(TemporaryDirectory())) / "setup & test"
        self.dest = self.parent / "portable"
        self.responses = {}
        for name in ("_BOOTSTRAP", "_SEVEN_ZIP", "_PACKAGE"):
            url, _, algorithm, _ = getattr(qemu, name)
            data = self.responses[url] = name.encode()
            pin = (url, len(data), algorithm, hashlib.new(algorithm, data).hexdigest())
            stack.enter_context(patch.object(qemu, name, pin))
        self.checksum = qemu._QEMU + ".sha512"
        self.responses[self.checksum] = (
            qemu._PACKAGE[3] + "  qemu-w64-setup-20260811.exe\n"
        ).encode()
        stack.enter_context(patch.multiple(qemu, _WINDOWS_X64=True,
                                          _TOOLS_SHA256=fingerprint(TOOLS),
                                          _RUNTIME_SHA256=fingerprint(RUNTIME)))
        self.open = stack.enter_context(patch.object(qemu, "build_opener")).return_value.open
        self.open.side_effect = lambda url, timeout: BytesIO(self.responses[url])
        self.run = stack.enter_context(patch.object(subprocess, "run", side_effect=self.extract))

    def extract(self, args, **kwargs):
        output = Path(args[3][2:])
        files = TOOLS if Path(args[0]).name == "7zr.exe" else RUNTIME
        write_files(output, files)
        return subprocess.CompletedProcess(args, 0)

    def test_installs_only_the_runtime_then_reuses_it_offline(self):
        target = self.dest
        if target.drive == Path.cwd().drive:
            target = Path(os.path.relpath(target))
        exe = qemu.install_windows_qemu(target)
        self.assertEqual(exe, self.dest / "qemu-system-x86_64.exe")
        self.assertTrue(exe.is_absolute())
        self.assertEqual(list(self.parent.iterdir()), [self.dest])
        self.assertEqual({p.relative_to(self.dest).as_posix(): p.read_bytes()
                          for p in self.dest.rglob("*") if p.is_file()}, RUNTIME)
        self.assertEqual([call.args[0] for call in self.open.call_args_list],
                         [self.checksum, qemu._BOOTSTRAP[0], qemu._SEVEN_ZIP[0], qemu._PACKAGE[0]])
        self.assertEqual(self.run.call_count, 2)
        first, second = self.run.call_args_list
        work = first.kwargs["cwd"]
        self.assertEqual(work.parent, self.parent)
        self.assertEqual(first.args[0], [str(work / "7zr.exe"), "x", "-y", f"-o{work / 'tools'}",
                                         str(work / "7z2606-x64.exe"), "7z.exe", "7z.dll"])
        self.assertEqual(second.args[0], [str(work / "tools" / "7z.exe"), "x", "-y",
                                          f"-o{work / 'runtime'}", str(work / "qemu-w64-setup-20260811.exe"),
                                          "qemu-system-x86_64.exe", "*.dll", r"share\*"])
        for call in (first, second):
            self.assertFalse(call.kwargs["shell"])
            self.assertEqual(call.kwargs["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.assertEqual(call.kwargs["stdin"], subprocess.DEVNULL)
            self.assertGreater(call.kwargs["timeout"], 0)
        self.open.reset_mock()
        self.run.reset_mock()
        self.assertEqual(qemu.install_windows_qemu(self.dest), exe)
        self.open.assert_not_called()
        self.run.assert_not_called()

    def test_unsupported_host_stops_before_creating_anything(self):
        with patch.object(qemu, "_WINDOWS_X64", False), self.assertRaisesRegex(ValueError, "Windows x64"):
            qemu.install_windows_qemu(self.dest)
        self.assertFalse(self.parent.exists())
        self.open.assert_not_called()
        self.run.assert_not_called()

    def test_rejects_mismatched_published_digest_or_filename(self):
        checksum = self.responses[self.checksum]
        for data in (b"bad", checksum.replace(b".exe", b".zip"), b"x" + checksum[1:],
                     checksum + b" " * 512):
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, "published"):
                self.responses[self.checksum] = data
                qemu.install_windows_qemu(self.dest)
            self.assertEqual(list(self.parent.iterdir()), [])
        self.run.assert_not_called()

    def test_corruption_truncation_and_oversize_stop_before_any_execution(self):
        for url, data in self.responses.copy().items():
            if url == self.checksum:
                continue
            for bad in (b"!" + data[1:], data[:-1], data + b"!"):
                with self.subTest(url=url, data=bad), self.assertRaises(ValueError):
                    self.responses[url] = bad
                    qemu.install_windows_qemu(self.dest)
                self.assertEqual(list(self.parent.iterdir()), [])
            self.responses[url] = data
        self.run.assert_not_called()

    def test_interrupted_transfer_leaves_an_existing_empty_folder_usable(self):
        self.dest.mkdir(parents=True)
        self.open.side_effect = [BytesIO(self.responses[self.checksum]), http.client.IncompleteRead(b"")]
        with self.assertRaisesRegex(OSError, "7zr.exe"):
            qemu.install_windows_qemu(self.dest)
        self.assertEqual(list(self.parent.iterdir()), [self.dest])
        self.assertEqual(list(self.dest.iterdir()), [])
        self.run.assert_not_called()
        self.open.side_effect = lambda url, timeout: BytesIO(self.responses[url])
        self.assertTrue(qemu.install_windows_qemu(self.dest).is_file())

    def test_failed_or_timed_out_extractor_leaves_no_install(self):
        for outcome, message in ((subprocess.CompletedProcess([], 2), "exit code 2"),
                                 (subprocess.TimeoutExpired([], 1), "timed out")):
            self.run.side_effect = [outcome]
            with self.subTest(message=message), self.assertRaisesRegex(OSError, message):
                qemu.install_windows_qemu(self.dest)
            self.assertEqual(list(self.parent.iterdir()), [])

    def test_damaged_extractor_and_incomplete_runtime_never_get_published(self):
        for tool, bad_file, calls in (("7zr.exe", "7z.dll", 1), ("7z.exe", "support.dll", 2)):
            def damaged(args, **kwargs):
                result = self.extract(args, **kwargs)
                if Path(args[0]).name == tool:
                    (Path(args[3][2:]) / bad_file).write_bytes(b"wrong")
                return result

            self.run.reset_mock()
            self.run.side_effect = damaged
            with self.subTest(tool=tool), self.assertRaises(ValueError):
                qemu.install_windows_qemu(self.dest)
            self.assertEqual(self.run.call_count, calls)
            self.assertEqual(list(self.parent.iterdir()), [])

    def test_nonempty_or_changed_destinations_are_preserved(self):
        write_files(self.dest, {"keep.txt": b"untouched"})
        with self.assertRaises(ValueError):
            qemu.install_windows_qemu(self.dest)
        for name in RUNTIME:
            write_files(self.dest, RUNTIME)
            (self.dest / name).write_bytes(b"changed")
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "empty destination"):
                qemu.install_windows_qemu(self.dest)
            self.assertEqual((self.dest / name).read_bytes(), b"changed")
        self.assertEqual((self.dest / "keep.txt").read_bytes(), b"untouched")
        self.open.assert_not_called()
        self.run.assert_not_called()

    def test_rejects_files_and_windows_junctions_before_download(self):
        write_files(self.parent, {"portable": b"keep"})
        with self.assertRaisesRegex(ValueError, "regular directory"):
            qemu.install_windows_qemu(self.dest)
        self.assertEqual(self.dest.read_bytes(), b"keep")
        junction = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        with patch.object(Path, "lstat", return_value=junction), self.assertRaisesRegex(ValueError, "directory"):
            qemu.install_windows_qemu(self.dest)
        self.open.assert_not_called()
        self.run.assert_not_called()

    def test_rename_race_accepts_only_a_verified_winner(self):
        def competing_install(source, destination):
            write_files(destination, RUNTIME if destination == self.dest else {"keep": b"other"})
            raise FileExistsError()

        with patch.object(Path, "rename", competing_install):
            self.assertTrue(qemu.install_windows_qemu(self.dest).is_file())
            with self.assertRaises(ValueError):
                qemu.install_windows_qemu(self.parent / "other")
        self.assertEqual((self.parent / "other" / "keep").read_bytes(), b"other")
        self.assertEqual(list(self.parent.glob(".qemu-*")), [])

    def test_only_github_release_asset_redirects_are_allowed(self):
        redirect = qemu._ReleaseRedirects().redirect_request
        target = "https://release-assets.githubusercontent.com/path"
        github = Request(qemu._BOOTSTRAP[0])
        self.assertEqual(redirect(github, None, 302, "", {}, target).full_url, target)
        for req, url in ((github, "https://example.org/"), (github, target.replace("https:", "http:")),
                         (Request(qemu._PACKAGE[0]), target)):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "redirect"):
                redirect(req, None, 302, "", {}, url)


if __name__ == "__main__":
    unittest.main()
