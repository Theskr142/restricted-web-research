# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline checks for the boot archive, emulator arguments and process lifetime."""
from io import BytesIO
from pathlib import Path
import stat
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import browser_vm as vm


def unpack_newc(test, raw):
    """Independently decode the newc fields and verify record and block boundaries."""
    stream = BytesIO(raw)
    test.assertEqual(len(raw) % 512, 0)
    files = {}

    def padding():
        count = -stream.tell() % 4
        test.assertEqual(stream.read(count), bytes(count))

    while True:
        test.assertEqual(stream.read(6), b"070701")
        fields = [int(stream.read(8), 16) for _ in range(13)]
        inode, mode, uid, gid, links, mtime, size, major, minor, rmajor, rminor, count, check = fields
        test.assertEqual(inode, len(files) + 1)
        test.assertEqual((uid, gid, links, mtime, major, minor, check), (0, 0, 1, 0, 0, 0, 0))
        name = stream.read(count)
        test.assertTrue(name.endswith(b"\0"))
        path = name[:-1].decode("utf-8")
        test.assertNotIn(path, files)
        padding()
        payload = stream.read(size)
        test.assertEqual(len(payload), size)
        padding()
        if path == "TRAILER!!!":
            test.assertEqual((mode, size), (0, 0))
            trailing = -stream.tell() % 512
            test.assertEqual(stream.read(), bytes(trailing))
            return files
        files[path] = SimpleNamespace(mode=mode, body=payload, device=(rmajor, rminor))


class InitrdTests(unittest.TestCase):
    def test_newc_padding_utf8_file_names_and_character_devices(self):
        output = BytesIO()
        archive = vm.Initrd(output)
        archive.folder("dev")
        for n in range(8):
            archive.entry("雪" + "x" * n, bytes(range(n)))
        archive.finish("#!/bin/sh\n")
        files = unpack_newc(self, output.getvalue())
        self.assertEqual(files["dev"].mode, stat.S_IFDIR | 0o755)
        for n in range(8):
            entry = files["雪" + "x" * n]
            self.assertEqual((entry.body, entry.mode), (bytes(range(n)), stat.S_IFREG | 0o644))
        for name, device in (("dev/console", (5, 1)), ("dev/null", (1, 3))):
            self.assertTrue(stat.S_ISCHR(files[name].mode))
            self.assertEqual(files[name].device, device)
        self.assertEqual(files["init"].mode, stat.S_IFREG | 0o755)

    def test_renderer_boot_files_are_reproducible(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("busybox", "virtio_blk.ko", "squashfs.ko", *vm.GUEST_FILES):
                (root / name).write_bytes(name.encode())
            with patch.object(vm, "HERE", root):
                vm.make_initrd(root / "first", root)
                vm.make_initrd(root / "second", root)
            first = (root / "first").read_bytes()
            self.assertEqual(first, (root / "second").read_bytes())
            files = unpack_newc(self, first)
            self.assertEqual(files["init"].body, vm.INIT.encode("ascii"))
            self.assertEqual(files["bin/busybox"].mode, stat.S_IFREG | 0o755)
            self.assertEqual(files["bin/busybox"].body, b"busybox")
            self.assertTrue(stat.S_ISLNK(files["bin/sh"].mode))
            self.assertEqual(files["bin/sh"].body, b"busybox")
            for name in ("virtio_blk.ko", "squashfs.ko"):
                self.assertEqual(files[name].body, name.encode())
            for name in vm.GUEST_FILES:
                self.assertEqual(files["app/" + name].body, name.encode())


class LaunchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "Folder, 雪"
        self.root.mkdir()
        self.exe = self.root / "qemu-system-x86_64"

    def test_runtime_paths_follow_setup_on_windows_and_posix(self):
        with patch.object(vm, "RUNTIME", self.root), patch.object(vm, "sys", SimpleNamespace(platform="linux")):
            config = self.root / "qemu-path.txt"
            for value in ("", self.exe.name, str(self.exe)):
                config.write_text(value, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "setup_browser.py"):
                    vm.find_qemu()
            self.exe.touch()
            self.assertEqual(vm.find_qemu(), self.exe)
            local = self.root / "qemu" / "qemu-system-x86_64.exe"
            local.parent.mkdir()
            local.touch()
            vm.sys.platform = "win32"
            self.assertEqual(vm.find_qemu(), local)

    def test_acceleration_selection_and_software_fallback(self):
        for cpu, system, kvm, mode in (
            ("x86_64", "linux", True, "kvm"), ("x86_64", "linux", False, "tcg"),
            ("x86_64", "darwin", False, "hvf"), ("arm64", "darwin", False, "tcg"),
            ("aarch64", "linux", True, "tcg"),
        ):
            with self.subTest(cpu=cpu, system=system, kvm=kvm), \
                    patch.object(vm.platform, "machine", return_value=cpu), \
                    patch.object(vm, "sys", SimpleNamespace(platform=system)), \
                    patch.object(vm.os, "access", return_value=kvm):
                self.assertEqual(vm.accelerator(), mode)

    def test_windows_hypervisor_enabled_disabled_and_unavailable(self):
        with patch.object(vm.platform, "machine", return_value="AMD64"), \
                patch.object(vm, "sys", SimpleNamespace(platform="win32")):
            for enabled, status, expected in ((1, 0, "whpx"), (0, 0, "tcg"), (1, 1, "tcg"), (0, OSError(), "tcg")):
                api = Mock()
                api.c_uint.return_value.value = enabled
                api.windll.WinHvPlatform.WHvGetCapability.side_effect = [status]
                with self.subTest(enabled=enabled, status=status), patch.dict("sys.modules", ctypes=api):
                    self.assertEqual(vm.accelerator(), expected)

    def test_installer_and_renderer_arguments(self):
        (self.root / "share").mkdir()
        disk = self.root / "system.sfs"
        for mode in ("whpx", "hvf", "kvm", "tcg"):
            with self.subTest(mode=mode), patch.object(vm, "accelerator", return_value=mode):
                args = vm.command(self.exe, self.root / "kernel", self.root / "boot", disk)
                self.assertEqual(args[0], str(self.exe))
                for option, expected in (("-display", "none"), ("-monitor", "none"), ("-nic", "none"),
                                         ("-kernel", str(self.root / "kernel")), ("-initrd", str(self.root / "boot")),
                                         ("-L", str(self.root / "share"))):
                    self.assertEqual(args[args.index(option) + 1], expected)
                drive = args[args.index("-drive") + 1]
                self.assertIn("readonly=on", drive)
                self.assertIn("file=" + str(disk).replace(",", ",,"), drive)
                log = self.root / "boot.log"
                setup = vm.command(self.exe, self.root / "kernel", self.root / "boot", serial_log=log)
                self.assertNotIn("-drive", setup)
                self.assertEqual(setup[setup.index("-serial") + 1], "file:" + str(log))
                for command in (args, setup):
                    backend = command[command.index("-accel") + 1].split(",")
                    self.assertEqual(backend[0], mode)
                    if mode == "whpx":
                        self.assertIn("kernel-irqchip=off", backend)

    def test_child_is_reaped_on_return_and_on_processing_error(self):
        for fail in (False, True):
            with self.subTest(fail=fail), patch.object(subprocess, "Popen") as start, \
                    patch.object(vm.threading, "Timer") as timer:
                child = start.return_value.__enter__.return_value
                child.poll.return_value = None

                def use_machine():
                    with vm.machine([str(self.exe)], self.root, 12) as process:
                        self.assertIs(process, child)
                        self.assertEqual(start.call_args.kwargs["cwd"], self.root)
                        env = start.call_args.kwargs["env"]
                        for key in ("HOME", "TMPDIR", "TEMP", "TMP"):
                            self.assertEqual(env[key], str(self.root))
                        if fail:
                            raise ValueError("Incomplete output")

                if fail:
                    with self.assertRaisesRegex(ValueError, "Incomplete output"):
                        use_machine()
                else:
                    use_machine()
                child.kill.assert_called_once()
                child.wait.assert_called_once()
                timer.return_value.cancel.assert_called_once()

    def test_windows_portable_firmware_and_disk_are_relative_to_the_unicode_runtime(self):
        directory = self.root / "scratch"
        directory.mkdir()
        runtime = self.root / ".browser-runtime"
        qemu = runtime / "qemu" / "qemu-system-x86_64.exe"
        (qemu.parent / "share").mkdir(parents=True)
        image = runtime / "image"
        with patch.object(vm, "sys", SimpleNamespace(platform="win32")), patch.object(vm, "RUNTIME", runtime), \
                patch.object(vm, "accelerator", return_value="whpx"), patch.object(subprocess, "Popen") as start:
            args = vm.command(qemu, image / "kernel", directory / "boot", image / "system.sfs")
            with vm.machine(args, directory, 5):
                self.assertEqual(start.call_args.kwargs["cwd"], runtime)
                self.assertEqual(start.call_args.kwargs["env"]["TEMP"], str(directory))
                self.assertEqual(args[args.index("-L") + 1], str(Path("qemu/share")))
                self.assertEqual(args[args.index("-kernel") + 1], str(Path("image/kernel")))
                self.assertEqual(args[args.index("-initrd") + 1], str(directory / "boot"))
                self.assertIn("readonly=on,file=" + str(Path("image/system.sfs")), args[args.index("-drive") + 1])
            setup = vm.command(qemu, runtime / "build/kernel", runtime / "build/boot",
                               serial_log=runtime / "build/log")
            self.assertEqual(setup[setup.index("-serial") + 1], "file:" + str(Path("build/log")))

    def test_watchdog_timeout_ends_process_and_reports_deadline(self):
        with patch.object(subprocess, "Popen") as start, patch.object(vm.threading, "Timer") as timer:
            child = start.return_value.__enter__.return_value
            with self.assertRaisesRegex(TimeoutError, "deadline"), vm.machine(["fixture"], self.root, 10):
                seconds, expire = timer.call_args.args
                self.assertEqual(seconds, 10)
                timer.return_value.start.assert_called_once()
                expire()
                child.poll.return_value = 1
            child.kill.assert_called_once()
            child.wait.assert_called_once()

    def test_windows_pipe_retries_during_startup_and_closes_after_render(self):
        pipe = BytesIO(b"ready\n")
        with patch.object(vm, "sys", SimpleNamespace(platform="win32")), patch.object(vm, "machine") as launch, \
                patch.object(vm, "accelerator", return_value="whpx"), patch.object(vm.time, "sleep") as delay, \
                patch.object(vm, "open", side_effect=[FileNotFoundError(), pipe], create=True) as connect:
            launch.return_value.__enter__.return_value.poll.return_value = None
            with vm.renderer(self.exe, self.root, self.root / "boot", self.root) as process:
                self.assertEqual(process.stdout.readline(), b"ready\n")
                self.assertIs(process.stdin, pipe)
                args = launch.call_args.args[0]
                channel = args[args.index("-chardev") + 1]
                self.assertTrue(channel.startswith("pipe,"))
                self.assertEqual(connect.call_args.args[0], "\\\\.\\pipe\\" + channel.split("path=")[1])
            delay.assert_called_once()
            self.assertTrue(pipe.closed)

    def test_windows_pipe_startup_stops_if_emulator_has_exited(self):
        with patch.object(vm, "sys", SimpleNamespace(platform="win32")), patch.object(vm, "machine") as launch, \
                patch.object(vm, "accelerator", return_value="whpx"), patch.object(vm, "time") as clock, \
                patch.object(vm, "open", side_effect=[FileNotFoundError()], create=True) as connect:
            launch.return_value.__enter__.return_value.poll.return_value = 1
            clock.monotonic.return_value = 0
            with self.assertRaises(OSError), vm.renderer(self.exe, self.root, self.root / "boot", self.root):
                self.fail("Renderer became available after the emulator stopped")
            connect.assert_called_once()
            clock.sleep.assert_not_called()

    def test_posix_renderer_uses_process_pipes(self):
        with patch.object(vm, "sys", SimpleNamespace(platform="linux")), patch.object(vm, "machine") as launch, \
                patch.object(vm, "accelerator", return_value="tcg"):
            with vm.renderer(self.exe, self.root, self.root / "boot", self.root) as process:
                self.assertIs(process, launch.return_value.__enter__.return_value)
                args = launch.call_args.args[0]
                self.assertTrue(args[args.index("-chardev") + 1].startswith("stdio,"))


if __name__ == "__main__":
    unittest.main()
