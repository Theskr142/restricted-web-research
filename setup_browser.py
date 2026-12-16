# SPDX-License-Identifier: GPL-2.0-or-later
"""Install a private browser runtime beside the project. Does not change any AI client."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import http.client
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from urllib.request import urlopen

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import browser_vm as vm
from research import ResearchError, check_browser_files


BASE = "https://dl-cdn.alpinelinux.org/alpine/v3.25/"
RELEASE = BASE + "releases/x86_64/"
KERNEL = "netboot-3.25.1/vmlinuz-virt"
KERNEL_HASH = "e0d2b6564c86a6979191387635e362b980ae948046dc0e4c85112064245adea2"
ROOTFS = "alpine-minirootfs-3.25.1-x86_64.tar.gz"
ROOTFS_HASH = "b1382140c8e6c1b83d2aa7a1e2f1ea96d049110e9e75f79ea64af63ec0fa5a53"
PACKAGES = ("chromium-headless-shell python3 poppler-utils font-dejavu font-noto font-noto-cjk "
            "font-noto-emoji su-exec squashfs-tools busybox-static linux-virt")
REPOS = ("main", "community")
APK_PATH = re.compile(r"(?:main|community)/x86_64/[A-Za-z0-9][A-Za-z0-9+._~-]{1,180}\.apk")
PREPARE = """#!/bin/sh
set -eu
export PATH=/usr/bin:/bin:/sbin:/usr/sbin
mount -t devtmpfs none /dev
mount -t proc none /proc
mount -t sysfs none /sys
exec 3<>/dev/vport0p1
"""
RESOLVE = PREPARE + f"""
apk --no-network --no-cache --no-progress --simulate fetch -R --url {PACKAGES} >&3
echo COMPLETE >&3
sleep 0.2
poweroff -f
"""
INSTALL = PREPARE + f"""
apk --no-network --no-cache --no-progress --no-scripts add {PACKAGES}
mkdir -p /app /work
mount -t tmpfs -o size=1024m tmpfs /work
fc-cache -f
gzip -dc /lib/modules/*/kernel/drivers/block/virtio_blk.ko.gz >/work/virtio_blk.ko
gzip -dc /lib/modules/*/kernel/fs/squashfs/squashfs.ko.gz >/work/squashfs.ko
# Larger blocks reduce virtual disk reads at Chromium startup. LZ4 trades
# some installation space for quicker decompression in every fresh guest.
mksquashfs / /work/system.sfs -noappend -no-progress -processors 2 -no-xattrs -one-file-system \\
    -comp lz4 -b 1M -e work media boot lib/modules init
send() {{
    echo "$(stat -c %s "$1") $(sha256sum "$1" | cut -c 1-64)" >&3
    cat "$1" >&3
}}
send /boot/vmlinuz-virt
send /bin/busybox.static
send /work/virtio_blk.ko
send /work/squashfs.ko
send /work/system.sfs
echo COMPLETE >&3
sleep 0.2
poweroff -f
"""


def download(url, path, max_mib, digest=None):
    """Bootstrap artifacts are pinned. Alpine verifies its own signed indexes and packages inside the VM."""
    for attempt in range(3):
        size, hasher = 0, sha256()
        try:
            with urlopen(url, timeout=90) as response, path.open("wb") as output:
                if not response.url.startswith("https://"):
                    raise ValueError("Expected an HTTPS package download.")
                while chunk := response.read(256 * 1024):
                    size += len(chunk)
                    if size > max_mib * vm.MIB:
                        raise ValueError("Browser dependency exceeds its download limit.")
                    hasher.update(chunk)
                    output.write(chunk)
                if size == 0 or int(response.headers.get("Content-Length", size)) != size:
                    raise OSError("Incomplete package download.")
            if digest and hasher.hexdigest() != digest:
                raise ValueError("The Alpine bootstrap checksum did not match.")
            return size
        except (OSError, http.client.HTTPException) as exc:
            if attempt == 2:
                raise OSError(f"Could not download {path.name}. Check connectivity and retry setup.") from exc


def make_installer(root, paths=()):
    """Construct the installer in a file, with no host extraction of Unix paths."""
    target = root / ("packages.cpio" if paths else "resolve.cpio")
    with target.open("wb") as output, tarfile.open(root / "rootfs.tar.gz", "r:gz") as tar:
        archive = vm.Initrd(output)
        for item in tar:
            name = item.name.removeprefix("./")
            if name in ("", ".", "etc/apk/repositories"):
                continue
            if item.isdir():
                archive.entry(name, mode=stat.S_IFDIR | item.mode)
            elif item.isfile():
                archive.entry(name, tar.extractfile(item).read(), stat.S_IFREG | item.mode)
            elif item.issym():
                archive.entry(name, item.linkname.encode(), stat.S_IFLNK | 0o777)
            else:
                raise ValueError("Unknown file type in Alpine bootstrap.")
        for repo in REPOS:
            archive.folder(f"media/{repo}")
            archive.folder(f"media/{repo}/x86_64")
            archive.entry(f"media/{repo}/x86_64/APKINDEX.tar.gz", (root / f"{repo}-index.tar.gz").read_bytes())
        archive.entry("etc/apk/repositories", b"/media/main\n/media/community\n")
        for path in paths:
            archive.entry("media/" + path, (root / "apk-packages" / Path(path).name).read_bytes())
        archive.finish(INSTALL if paths else RESOLVE)
    return target


def resolve_packages(root, qemu):
    args = vm.command(qemu, root / "kernel25", make_installer(root), serial_log=root / "resolve.log")
    with vm.machine(args, root, 120) as process:
        lines = []
        while len(lines) <= 600:
            line = process.stdout.readline(256)
            if not line.endswith(b"\n"):
                break
            lines.append(line.decode("ascii").rstrip("\r\n"))
            if lines[-1] == "COMPLETE":
                break
    if not lines or lines[-1] != "COMPLETE":
        raise ValueError("Cannot resolve the signed Alpine package index. Check QEMU and retry setup.")
    paths = [line.removeprefix("/media/") for line in lines[:-1]]
    if not 1 <= len(paths) <= 600 or not all(APK_PATH.fullmatch(path) for path in paths):
        raise ValueError("Unexpected package list from the Alpine installer.")
    return paths


def receive(stream, path):
    header = stream.readline(90)
    if not re.fullmatch(rb"[1-9][0-9]{0,9} [0-9a-f]{64}\n", header):
        raise ValueError("Linux image installation stopped. Check virtualization support and available memory.")
    length, digest = header.split()
    remaining = int(length)
    if remaining > 1024 * vm.MIB:
        raise ValueError("The Linux image exceeds its maximum size.")
    checksum = sha256()
    with path.open("wb") as dest:
        while remaining:
            chunk = stream.read(min(remaining, vm.MIB))
            if not chunk:
                raise ValueError("Incomplete Linux image transfer.")
            dest.write(chunk)
            checksum.update(chunk)
            remaining -= len(chunk)
    if checksum.hexdigest().encode() != digest:
        raise ValueError("Linux image transfer checksum failed.")


def build_image(root, qemu, paths):
    image = root / "image"
    image.mkdir()
    args = vm.command(qemu, root / "kernel25", make_installer(root, paths), serial_log=root / "install.log")
    with vm.machine(args, root, 1200) as process:
        for filename in vm.BOOT_FILES:
            receive(process.stdout, image / filename)
        if process.stdout.readline(32) != b"COMPLETE\n":
            raise ValueError("Linux image installation did not complete.")
    return image


def prepare(root, qemu):
    print("Getting the Alpine Linux bootstrap and package indexes.", flush=True)
    download(RELEASE + KERNEL, root / "kernel25", 32, KERNEL_HASH)
    download(RELEASE + ROOTFS, root / "rootfs.tar.gz", 8, ROOTFS_HASH)
    for repo in REPOS:
        download(BASE + repo + "/x86_64/APKINDEX.tar.gz", root / f"{repo}-index.tar.gz", 16)
    paths = resolve_packages(root, qemu)
    folder = root / "apk-packages"
    folder.mkdir()

    def package(path):
        return download(BASE + path, folder / Path(path).name, 256)

    print(f"Downloading {len(paths)} packages for the isolated browser.", flush=True)
    total = 0
    with ThreadPoolExecutor(max_workers=6) as pool:
        for index, size in enumerate(pool.map(package, paths), start=1):
            total += size
            if index % 40 == 0 or index == len(paths):
                print(f"  {index}/{len(paths)} packages, {total // vm.MIB} MiB", flush=True)
    print("Checking signed packages and building a read-only Linux image. This can take several minutes.",
          flush=True)
    return build_image(root, qemu, paths)


def probe(image, qemu):
    import browser_worker
    print("Testing Chromium, JavaScript and screenshots with an offline example.", flush=True)
    settings = dict(expand=True, scroll=0, screenshot=True, pdf_page=1)
    result = browser_worker.browse("https://example.org/", 0, settings, browser_worker.OfflineSample(),
                                   image=image, qemu=qemu)
    if not result["image"] or not all(word in result["page"]["text"]
                                      for word in ("Rendered offline", "Inside details")):
        raise ValueError("The offline browser did not render its test page.")


def select_qemu():
    if sys.platform == "win32":
        from browser_qemu import install_windows_qemu
        print("Preparing the verified, portable Windows copy of QEMU.", flush=True)
        return install_windows_qemu(vm.RUNTIME / "qemu")
    location = shutil.which("qemu-system-x86_64")
    if not location or not Path(location).is_absolute():
        raise ValueError("Install qemu-system-x86_64 with your system package manager and retry setup.")
    return Path(location).resolve()


def install(refresh):
    check_browser_files()
    if sys.platform == "win32":
        for filename in ("win_worker.py", "browser_qemu.py"):
            if not Path(__file__).with_name(filename).is_file():
                raise ValueError(f"Missing {filename}. Extract the complete browser package.")
    if vm.IMAGE.is_dir() and not refresh and not all((vm.IMAGE / name).is_file() for name in vm.BOOT_FILES):
        raise ValueError("The existing Linux image is incomplete. Run python setup_browser.py --refresh.")
    vm.RUNTIME.mkdir(exist_ok=True)
    qemu = select_qemu()
    check = subprocess.run([str(qemu), "--version"], stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if check.returncode or not check.stdout.startswith(b"QEMU emulator version "):
        raise ValueError("Could not start qemu-system-x86_64.")
    print(f"Virtualization mode is {vm.accelerator()}.", flush=True)
    if vm.accelerator() == "tcg":
        print("Software emulation can be slow. Hardware virtualization is recommended.", flush=True)
    if vm.IMAGE.is_dir() and not refresh:
        probe(vm.IMAGE, qemu)
    else:
        with TemporaryDirectory(prefix="build-", dir=vm.RUNTIME) as directory:
            root = Path(directory)
            image = prepare(root, qemu)
            probe(image, qemu)
            # Keep the working image outside the temporary build directory
            # until replacement succeeds, even if Ctrl+C interrupts a rename.
            previous = vm.RUNTIME / ("previous-" + root.name)
            try:
                if vm.IMAGE.exists():
                    if (not vm.IMAGE.is_dir() or any(p.name not in vm.BOOT_FILES or not p.is_file()
                                                     for p in vm.IMAGE.iterdir())):
                        raise ValueError("Unexpected files in the existing image. Install in a fresh project folder.")
                    vm.IMAGE.rename(previous)
                image.rename(vm.IMAGE)
            finally:
                if previous.exists() and not vm.IMAGE.exists():
                    previous.rename(vm.IMAGE)
            if previous.exists():
                previous.rename(root / "replaced")
    if sys.platform != "win32":
        config = vm.RUNTIME / "qemu-path.txt"
        config.write_text(str(qemu), encoding="utf-8")
    print("Browser ready. Try python browser_app.py or python research.py --browse --self-test.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--refresh", action="store_true",
                        help="build and test a new image with current Alpine packages before replacing the old one")
    args = parser.parse_args()
    if sys.platform not in ("win32", "linux", "darwin"):
        parser.error("Use Windows x64, Linux or macOS.")
    try:
        install(args.refresh)
    except (OSError, ValueError, ResearchError, subprocess.SubprocessError, tarfile.TarError) as exc:
        print(f"Browser setup failed. {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Browser setup canceled.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
