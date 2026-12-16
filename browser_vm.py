# SPDX-License-Identifier: GPL-2.0-or-later
"""Boot a disposable x86-64 Linux guest without a NIC, host mounts or a monitor."""
from contextlib import contextmanager
import io
import os
from pathlib import Path
import platform
import secrets
import stat
import subprocess
import sys
import threading
import time
from types import SimpleNamespace


HERE = Path(__file__).resolve().parent
RUNTIME = HERE / ".browser-runtime"
IMAGE = RUNTIME / "image"
BOOT_FILES = ("vmlinuz", "busybox", "virtio_blk.ko", "squashfs.ko", "system.sfs")
GUEST_FILES = ("browser_guest.py", "browser_chromium.py", "browser_dom.js", "browser_pdf.py")
MIB = 1024 * 1024


class Initrd:
    """Write a Linux 'newc' initramfs without requiring host-side Unix tools."""

    def __init__(self, output):
        self.out = output
        self.inode = 0

    def pad(self, alignment=4):
        self.out.write(b"\0" * (-self.out.tell() % alignment))

    def entry(self, path, data=b"", mode=stat.S_IFREG | 0o644, device=(0, 0)):
        self.inode += 1
        name = path.encode() + b"\0"
        fields = (self.inode, mode, 0, 0, 1, 0, len(data), 0, 0, *device, len(name), 0)
        self.out.write(b"070701" + "".join(f"{n:08x}" for n in fields).encode() + name)
        self.pad()
        self.out.write(data)
        self.pad()

    def folder(self, path):
        self.entry(path, mode=stat.S_IFDIR | 0o755)

    def finish(self, init):
        self.entry("dev/console", mode=stat.S_IFCHR | 0o600, device=(5, 1))
        self.entry("dev/null", mode=stat.S_IFCHR | 0o666, device=(1, 3))
        self.entry("init", init.encode("ascii"), stat.S_IFREG | 0o755)
        self.entry("TRAILER!!!", mode=0)
        self.pad(512)


def find_qemu():
    # The worker inherits no PATH. The setup tool records a trusted absolute
    # executable path for system installations. Windows can use its local copy.
    local = RUNTIME / "qemu" / "qemu-system-x86_64.exe"
    if sys.platform == "win32" and local.is_file():
        return local
    location = RUNTIME / "qemu-path.txt"
    if location.is_file():
        path = Path(location.read_text(encoding="utf-8").strip())
        if path.is_absolute() and path.is_file():
            return path
    raise ValueError("Browser runtime unavailable. Run python setup_browser.py in the extracted folder.")


def accelerator():
    if platform.machine().lower() not in ("amd64", "x86_64"):
        return "tcg"
    if sys.platform == "win32":
        import ctypes
        present, size = ctypes.c_uint(), ctypes.c_uint()
        try:
            rc = ctypes.windll.WinHvPlatform.WHvGetCapability(0, ctypes.byref(present), 4, ctypes.byref(size))
            if rc == 0 and present.value:
                return "whpx"
        except (AttributeError, OSError):
            pass
    elif sys.platform == "linux" and os.access("/dev/kvm", os.R_OK | os.W_OK):
        return "kvm"
    elif sys.platform == "darwin":
        return "hvf"
    return "tcg"


def _portable_root(qemu):
    # Windows starts the executable and sets its working directory using
    # Unicode. QEMU's firmware and raw disk readers can lose non-ASCII names
    # passed as absolute arguments. Keep these paths relative to the runtime.
    if sys.platform == "win32" and Path(qemu) == RUNTIME / "qemu" / "qemu-system-x86_64.exe":
        return RUNTIME
    return None


def command(qemu, kernel, initrd, system=None, *, serial_log=None):
    """A read-only system image and one private pipe are the only data devices."""
    root = _portable_root(qemu)

    def filename(path):
        if root is not None and path.is_relative_to(root):
            return str(path.relative_to(root))
        return str(path)

    accel = accelerator()
    # The Windows 11.1.0 build can stop during Linux boot with WHPX's
    # default interrupt controller. Keep CPU acceleration and let QEMU
    # handle interrupts, for both setup and each disposable browser.
    backend = "whpx,kernel-irqchip=off" if accel == "whpx" else accel
    args = [str(qemu), "-no-user-config", "-nodefaults", "-no-reboot", "-display", "none",
            "-monitor", "none", "-nic", "none", "-machine", "pc", "-accel", backend,
            "-cpu", "host" if accel in ("kvm", "hvf") else "max", "-smp", "2",
            "-m", "2048" if system else "4096", "-kernel", filename(kernel), "-initrd", filename(initrd),
            "-append", "console=ttyS0 quiet loglevel=3 rdinit=/init panic=-1",
            "-serial", "file:" + filename(serial_log) if serial_log else "null",
            "-chardev", "stdio,id=private,signal=off", "-device", "virtio-serial-pci",
            "-device", "virtserialport,chardev=private,name=research"]
    if (qemu.parent / "share").is_dir():
        args += ["-L", filename(qemu.parent / "share")]
    if system:
        disk = filename(system).replace(",", ",,")
        args += ["-drive", f"if=virtio,format=raw,readonly=on,file={disk}"]
    return args


@contextmanager
def machine(args, directory, timeout, *, diagnostics=subprocess.DEVNULL):
    """Close the emulator and all pipes even if a guest stalls or sends invalid data."""
    env = {k: os.environ[k] for k in ("WINDIR", "SYSTEMROOT", "SYSTEMDRIVE", "LANG", "LC_ALL")
           if k in os.environ}
    env.update(HOME=str(directory), TMPDIR=str(directory), TEMP=str(directory), TMP=str(directory))
    with subprocess.Popen(args, cwd=_portable_root(args[0]) or directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=diagnostics, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as vm:
        expired = threading.Event()

        def stop():
            expired.set()
            vm.kill()

        watchdog = threading.Timer(timeout, stop)
        watchdog.daemon = True
        watchdog.start()
        try:
            yield vm
        finally:
            watchdog.cancel()
            if vm.poll() is None:
                vm.kill()
            vm.wait()
            if expired.is_set():
                raise TimeoutError("The isolated browser exceeded its deadline.")


@contextmanager
def renderer(qemu, image, initrd, directory):
    """Use a fresh local pipe for bulk transfers on Windows, never a TCP listener."""
    args = command(qemu, image / "vmlinuz", initrd, image / "system.sfs")
    if sys.platform != "win32":
        with machine(args, directory, 180) as process:
            yield process
        return
    # Windows QEMU's console backend processes keyboard input byte by byte.
    # Its named-pipe backend can carry multi-megabyte documents in blocks.
    name = "restricted-reader-" + secrets.token_hex(20)
    args[args.index("-chardev") + 1] = "pipe,id=private,path=" + name
    with machine(args, directory, 180) as process:
        deadline = time.monotonic() + 15
        while True:
            try:
                pipe = open("\\\\.\\pipe\\" + name, "r+b", buffering=0)
                break
            except FileNotFoundError:
                if process.poll() is not None or time.monotonic() >= deadline:
                    raise
                time.sleep(0.025)
        with pipe, io.BufferedReader(pipe) as reader:
            yield SimpleNamespace(stdin=pipe, stdout=reader)


# Keep trusted application code outside the persistent Linux image so a source
# update does not require repacking hundreds of megabytes of dependencies.
INIT = """#!/bin/sh
set -eu
export PATH=/bin
busybox mount -t devtmpfs none /dev
busybox mount -t proc none /proc
busybox mount -t sysfs none /sys
busybox insmod /virtio_blk.ko
busybox insmod /squashfs.ko
for n in $(busybox seq 1 100); do
    [ -b /dev/vda ] && [ -c /dev/vport0p1 ] && break
    busybox sleep 0.02
done
busybox mount -r -t squashfs /dev/vda /system
busybox mount -t tmpfs -o nosuid,nodev,size=4m tmpfs /system/app
busybox cp /app/* /system/app/
busybox mount -o remount,ro tmpfs /system/app
busybox mount --bind /proc /system/proc
busybox mount --bind /sys /system/sys
busybox mount --bind /dev /system/dev
busybox mkdir -p /system/dev/shm
busybox mount -t tmpfs -o nosuid,nodev,size=256m tmpfs /system/dev/shm
busybox mount -t tmpfs -o mode=1777,nosuid,nodev,size=384m tmpfs /system/tmp
export PATH=/usr/bin:/bin:/usr/sbin:/sbin HOME=/tmp/profile LANG=C.UTF-8
exec 3<>/dev/vport0p1
# Chromium needs a proper Linux root namespace for its own process sandbox.
exec /bin/busybox switch_root /system /bin/sh -c '
    /sbin/su-exec 1000:1000 /usr/bin/python3 -I -B /app/browser_guest.py <&3 >&3 3>&-
    sleep 0.2
    poweroff -f'
"""


def make_initrd(target, image=IMAGE):
    with target.open("wb") as output:
        archive = Initrd(output)
        for folder in ("app", "bin", "dev", "proc", "sys", "system"):
            archive.folder(folder)
        archive.entry("bin/busybox", (image / "busybox").read_bytes(), stat.S_IFREG | 0o755)
        archive.entry("bin/sh", b"busybox", stat.S_IFLNK | 0o777)
        for name in ("virtio_blk.ko", "squashfs.ko"):
            archive.entry(name, (image / name).read_bytes())
        for name in GUEST_FILES:
            archive.entry("app/" + name, (HERE / name).read_bytes())
        archive.finish(INIT)
