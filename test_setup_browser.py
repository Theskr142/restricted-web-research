# SPDX-License-Identifier: GPL-2.0-or-later
"""Run the browser installer with in-memory downloads and simulated guest output."""
from contextlib import contextmanager, ExitStack, nullcontext, redirect_stderr, redirect_stdout
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import browser_vm as vm
import browser_worker
import setup_browser as setup
from test_browser_vm import unpack_newc


def response(body, size=None):
    stream = BytesIO(body)
    stream.headers = {} if size is None else {"Content-Length": str(size)}
    stream.url = "https://example.org/test"
    return stream


def frame(body):
    return f"{len(body)} {sha256(body).hexdigest()}\n".encode() + body


def miniroot():
    data = BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        for name in ("./bin", "./dev", "./etc", "./etc/apk", "./media"):
            folder = tarfile.TarInfo(name)
            folder.type = tarfile.DIRTYPE
            folder.mode = 0o755
            tar.addfile(folder)
        for name, payload in (("./bin/busybox", b"busybox"), ("./etc/apk/repositories", b"old")):
            item = tarfile.TarInfo(name)
            item.mode = 0o755
            item.size = len(payload)
            tar.addfile(item, BytesIO(payload))
        link = tarfile.TarInfo("./bin/sh")
        link.type = tarfile.SYMTYPE
        link.linkname = "busybox"
        tar.addfile(link)
    return data.getvalue()


class TransferTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "fixture.apk"

    def test_download_retries_incomplete_or_interrupted_transfers_from_byte_zero(self):
        body = b"final"
        attempts = [response(b"incomplete", 100), ConnectionError(), response(body)]
        with patch.object(setup, "urlopen", side_effect=attempts) as fetch:
            self.assertEqual(setup.download("https://example.org/test", self.path, 1, sha256(body).hexdigest()), 5)
            self.assertEqual(fetch.call_count, 3)
            self.assertEqual(self.path.read_bytes(), body)

    def test_download_failures_report_name_or_specific_limit(self):
        url = "https://example.org/test"
        with patch.object(setup, "urlopen", side_effect=TimeoutError()), \
                self.assertRaisesRegex(OSError, "fixture.apk"):
            setup.download(url, self.path, 1)
        for body, reason in ((b"updated", "checksum"), (bytes(vm.MIB + 1), "limit")):
            with self.subTest(reason=reason), patch.object(setup, "urlopen", return_value=response(body)):
                with self.assertRaisesRegex(ValueError, reason):
                    setup.download(url, self.path, 1, sha256(b"original").hexdigest())

    def test_multiple_image_parts_keep_binary_boundaries(self):
        parts = (bytes(vm.MIB) + b"\n\0", b"\xffsecond\n")
        stream = BytesIO(b"".join(map(frame, parts)) + b"COMPLETE\n")
        for part in parts:
            setup.receive(stream, self.path)
            self.assertEqual(self.path.read_bytes(), part)
        self.assertEqual(stream.read(), b"COMPLETE\n")

    def test_incomplete_or_damaged_image_is_reported(self):
        packet = frame(b"abc")
        for message, reason in ((b"", "stopped"), (packet[:-1], "Incomplete"),
                                (packet[:-1] + b"x", "checksum"),
                                (b"1073741825 " + b"0" * 64 + b"\n", "maximum size")):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                setup.receive(BytesIO(message), self.path)


class InstallTests(unittest.TestCase):
    """Exercise the complete setup path up to the boundaries of HTTPS, QEMU and Chromium."""

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        enter = stack.enter_context
        root = Path(enter(TemporaryDirectory())).resolve()
        self.qemu = root / "QEMU 雪"
        self.qemu.touch()
        runtime = root / "runtime"
        enter(patch.object(vm, "RUNTIME", runtime))
        enter(patch.object(vm, "IMAGE", runtime / "image"))
        enter(patch.object(vm, "accelerator", return_value="tcg"))
        enter(patch.object(setup, "sys", SimpleNamespace(platform="linux")))
        enter(patch.object(setup.shutil, "which", return_value=str(self.qemu)))
        enter(redirect_stdout(StringIO()))
        self.version = enter(patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
            [], 0, b"QEMU emulator version fixture")))
        rootfs = miniroot()
        enter(patch.object(setup, "ROOTFS_HASH", sha256(rootfs).hexdigest()))
        enter(patch.object(setup, "KERNEL_HASH", sha256(b"kernel").hexdigest()))
        self.packages = {"main/x86_64/tool-2.0-r1.apk": b"\0tool",
                         "community/x86_64/book++-1.1-r0.apk": b"book\n"}
        self.downloads = {setup.RELEASE + setup.KERNEL: b"kernel", setup.RELEASE + setup.ROOTFS: rootfs}
        self.downloads.update({setup.BASE + repo + "/x86_64/APKINDEX.tar.gz": repo.encode() for repo in setup.REPOS})
        self.downloads.update({setup.BASE + path: body for path, body in self.packages.items()})
        self.fetch = enter(patch.object(setup, "urlopen",
                                        side_effect=lambda url, timeout: response(self.downloads[url])))
        self.archives = []
        self.resolved = b"".join(b"/media/" + path.encode() + b"\n" for path in self.packages) + b"COMPLETE\n"
        self.expected = {name: b"new\0" + name.encode() for name in vm.BOOT_FILES}
        self.installed = b"".join(map(frame, self.expected.values())) + b"COMPLETE\n"
        enter(patch.object(vm, "machine", self.machine))
        self.render = enter(patch.object(browser_worker, "browse", return_value={
            "page": {"text": "Rendered offline\nInside details", "expanded": 1}, "image": "fixture"}))

    @contextmanager
    def machine(self, args, directory, timeout):
        self.assertEqual(args[0], str(self.qemu))
        self.assertGreater(timeout, 0)
        self.assertEqual(Path(args[args.index("-kernel") + 1]).read_bytes(), b"kernel")
        raw = Path(args[args.index("-initrd") + 1]).read_bytes()
        self.archives.append(raw)
        files = unpack_newc(self, raw)
        self.assertEqual(files["bin/busybox"].mode, stat.S_IFREG | 0o755)
        self.assertTrue(stat.S_ISLNK(files["bin/sh"].mode))
        self.assertEqual(files["bin/sh"].body, b"busybox")
        self.assertEqual(files["etc/apk/repositories"].body, b"/media/main\n/media/community\n")
        for repo in setup.REPOS:
            self.assertEqual(files[f"media/{repo}/x86_64/APKINDEX.tar.gz"].body, repo.encode())
        packages = {name.removeprefix("media/"): entry.body for name, entry in files.items() if name.endswith(".apk")}
        if files["init"].body == setup.RESOLVE.encode():
            self.assertEqual(packages, {})
            reply = self.resolved
        else:
            self.assertEqual(files["init"].body, setup.INSTALL.encode())
            self.assertEqual(packages, self.packages)
            reply = self.installed
        yield SimpleNamespace(stdout=BytesIO(reply))

    def current(self):
        self.assertEqual(list(vm.RUNTIME.glob("build-*")), [])
        self.assertEqual(list(vm.RUNTIME.glob("previous-*")), [])
        return {p.name: p.read_bytes() for p in vm.IMAGE.iterdir()}

    def test_fresh_install_offline_reuse_and_reproducible_refresh(self):
        setup.install(False)
        self.assertEqual(self.current(), self.expected)
        self.assertCountEqual([call.args[0] for call in self.fetch.call_args_list], self.downloads)
        self.assertEqual(vm.find_qemu(), self.qemu)
        self.assertIsInstance(self.render.call_args.args[3], browser_worker.OfflineSample)
        self.assertEqual(len(self.archives), 2)
        self.fetch.reset_mock()
        setup.install(False)
        self.fetch.assert_not_called()
        self.assertEqual(len(self.archives), 2)
        self.assertEqual(self.render.call_args.kwargs["image"], vm.IMAGE)
        setup.install(True)
        self.assertEqual(self.current(), self.expected)
        self.assertEqual(self.archives[:2], self.archives[2:])
        self.assertEqual(self.render.call_count, 3)

    def test_windows_uses_the_portable_dependency(self):
        with patch.object(setup.sys, "platform", "win32"), \
                patch("browser_qemu.install_windows_qemu", return_value=self.qemu) as installer:
            setup.install(False)
        installer.assert_called_once_with(vm.RUNTIME / "qemu")
        self.assertEqual(self.current(), self.expected)
        self.assertFalse((vm.RUNTIME / "qemu-path.txt").exists())

    def test_package_list_stops_at_complete_without_waiting_for_guest_shutdown(self):
        names = [f"main/x86_64/lib{i}-1.0-r0.apk" for i in range(600)]
        lines = "".join(f"/media/{name}\n" for name in names)
        stream = BytesIO((lines + "COMPLETE\n").encode() + b"later output")
        guest = nullcontext(SimpleNamespace(stdout=stream))
        with patch.object(setup, "make_installer", return_value=vm.RUNTIME / "fixture"), \
                patch.object(vm, "machine", return_value=guest):
            self.assertEqual(setup.resolve_packages(vm.RUNTIME, self.qemu), names)
        self.assertEqual(stream.read(), b"later output")

    def test_unavailable_emulator_stops_before_downloading(self):
        for missing in (True, False):
            with self.subTest(missing=missing):
                self.version.return_value = subprocess.CompletedProcess([], 1, b"")
                with patch.object(setup.shutil, "which", return_value=None if missing else str(self.qemu)):
                    with self.assertRaisesRegex(ValueError, "qemu-system-x86_64"):
                        setup.install(False)
                self.fetch.assert_not_called()
                self.assertFalse(vm.IMAGE.exists())

    def test_incomplete_project_or_image_fails_before_setup_downloads(self):
        import research
        with patch.object(research, "BROWSER_WORKER", vm.RUNTIME / "browser_worker.py"):
            with self.assertRaisesRegex(research.ResearchError, "Missing browser_worker.py"):
                setup.install(False)
        vm.IMAGE.mkdir(parents=True)
        (vm.IMAGE / "vmlinuz").write_bytes(b"old")
        with self.assertRaisesRegex(ValueError, "--refresh"):
            setup.install(False)
        self.fetch.assert_not_called()
        self.version.assert_not_called()
        self.assertEqual(self.current(), {"vmlinuz": b"old"})
        setup.install(True)
        self.assertEqual(self.current(), self.expected)

    def test_incomplete_package_resolution_or_image_never_reaches_browser(self):
        complete = self.resolved
        for listing in (b"", b"COMPLETE\n", b"/media/main/x86_64/sample.apk\n", b"Missing package\nCOMPLETE\n"):
            self.resolved = listing
            with self.subTest(listing=listing), self.assertRaises(ValueError):
                setup.install(False)
            self.assertFalse(vm.IMAGE.exists())
        self.resolved = complete
        self.installed = self.installed.removesuffix(b"COMPLETE\n")
        with self.assertRaisesRegex(ValueError, "did not complete"):
            setup.install(False)
        self.assertFalse(vm.IMAGE.exists())
        self.assertEqual(list(vm.RUNTIME.iterdir()), [])
        self.render.assert_not_called()

    def test_unsuccessful_probe_keeps_previous_image(self):
        vm.IMAGE.mkdir(parents=True)
        (vm.IMAGE / "vmlinuz").write_bytes(b"previous")
        for reply in ({"image": None, "page": {"text": "Rendered offline Inside details"}},
                      {"image": "fixture", "page": {"text": "Waiting"}}):
            self.render.return_value = reply
            with self.subTest(reply=reply), self.assertRaisesRegex(ValueError, "offline browser"):
                setup.install(True)
            self.assertEqual(self.current(), {"vmlinuz": b"previous"})

    def test_cancel_between_refresh_renames_restores_previous_image(self):
        vm.IMAGE.mkdir(parents=True)
        (vm.IMAGE / "vmlinuz").write_bytes(b"previous")
        rename = Path.rename
        for phase in ("after backup", "before replacement"):
            def interrupt(source, destination):
                if phase == "before replacement" and destination == vm.IMAGE and source.name == "image":
                    raise KeyboardInterrupt
                result = rename(source, destination)
                if phase == "after backup" and source == vm.IMAGE:
                    raise KeyboardInterrupt
                return result

            with self.subTest(phase=phase), patch.object(Path, "rename", interrupt):
                with self.assertRaises(KeyboardInterrupt):
                    setup.install(True)
                self.assertEqual(self.current(), {"vmlinuz": b"previous"})

    def test_failed_rename_rolls_back_and_unrelated_files_are_preserved(self):
        vm.IMAGE.mkdir(parents=True)
        (vm.IMAGE / "vmlinuz").write_bytes(b"previous")
        rename = Path.rename

        def locked(source, destination):
            if destination == vm.IMAGE and source.name == "image":
                raise PermissionError("Image in use")
            return rename(source, destination)

        with patch.object(Path, "rename", locked), self.assertRaisesRegex(PermissionError, "Image in use"):
            setup.install(True)
        self.assertEqual(self.current(), {"vmlinuz": b"previous"})
        (vm.IMAGE / "notes.txt").write_bytes(b"keep")
        with self.assertRaisesRegex(ValueError, "Unexpected files"):
            setup.install(True)
        self.assertEqual(self.current(), {"vmlinuz": b"previous", "notes.txt": b"keep"})

    def test_backup_survives_when_the_destination_is_still_locked_during_rollback(self):
        vm.IMAGE.mkdir(parents=True)
        (vm.IMAGE / "vmlinuz").write_bytes(b"previous")
        rename = Path.rename

        def locked(source, destination):
            if destination == vm.IMAGE:
                raise PermissionError("Still locked")
            return rename(source, destination)

        with patch.object(Path, "rename", locked), self.assertRaisesRegex(PermissionError, "Still locked"):
            setup.install(True)
        self.assertEqual(list(vm.RUNTIME.glob("build-*")), [])
        self.assertEqual([p.read_bytes() for p in vm.RUNTIME.glob("previous-*/vmlinuz")], [b"previous"])


class SetupCliTests(unittest.TestCase):
    def test_refresh_failure_and_cancellation_have_distinct_diagnostics(self):
        for error, code, reason in ((OSError("fixture"), 1, "fixture"), (KeyboardInterrupt(), 130, "canceled")):
            with self.subTest(code=code), patch.object(sys, "argv", ["setup_browser.py", "--refresh"]), \
                    patch.object(setup, "install", side_effect=error) as run, redirect_stderr(StringIO()) as log:
                self.assertEqual(setup.main(), code)
                run.assert_called_once_with(True)
                self.assertIn(reason, log.getvalue())
                self.assertNotIn("Traceback", log.getvalue())


if __name__ == "__main__":
    unittest.main()
