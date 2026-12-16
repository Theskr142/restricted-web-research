# SPDX-License-Identifier: GPL-2.0-or-later
"""Install a private copy of QEMU 11.1.0 for the optional Windows x64 browser."""
import hashlib
import http.client
import os
from pathlib import Path
import platform
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener


_WINDOWS_X64 = sys.platform == "win32" and platform.machine().lower() in ("amd64", "x86_64")
_EXE = "qemu-system-x86_64.exe"
_RELEASE = "https://github.com/ip7z/7zip/releases/download/26.06/"
_QEMU = "https://qemu.weilnetz.de/w64/2026/qemu-w64-setup-20260811"
# Sizes and digests from the ip7z/7zip release assets and the mirror's .sha512 file.
_BOOTSTRAP = (_RELEASE + "7zr.exe", 600_064, "sha256",
              "e80db2dad715a6c5adabe292d31ed54e11f4e9b99ca349827b50573b175891bc")
_SEVEN_ZIP = (_RELEASE + "7z2606-x64.exe", 1_659_704, "sha256",
              "9b697f65ecc2d9b0152f5ee96d72dde522a7827690349d9307935dacf40f42ec")
_PACKAGE = (_QEMU + ".exe", 206_615_928, "sha512",
            "5bcf9eed634e8575a37b74f445af41a2fe4106da512d0c30c368301d4c105037"
            "fdfab40a5287367a28a957624cddebbc8c07e16c88ab6634f554cdf3d16bf543")
# Fingerprints of the extracted files from those exact archives (see _fingerprint).
_TOOLS_SHA256 = "90891ffcb51f7ddad35a812fdcedb447e4fd542aec454414292ce02a0006e2ae"
_RUNTIME_SHA256 = "42b93c037ac75439dd26c373582b11137375fc19f69821a98e62377346bbb68e"


class _ReleaseRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # GitHub serves its release bytes from a separate HTTPS host.
        target = urlsplit(newurl)
        if (req.host != "github.com" or target.scheme != "https"
                or target.netloc != "release-assets.githubusercontent.com"):
            raise ValueError("Unexpected redirect while downloading the QEMU dependencies.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download(opener, work, url, size, algorithm, expected):
    path = work / url.rsplit("/", 1)[1]
    digest = hashlib.new(algorithm)
    try:
        with opener.open(url, timeout=60) as source, path.open("xb") as output:
            while chunk := source.read(min(1024 * 1024, size + 1)):
                size -= len(chunk)
                if size < 0:
                    raise ValueError(f"{path.name} exceeds its expected download size.")
                digest.update(chunk)
                output.write(chunk)
    except (OSError, http.client.HTTPException) as exc:
        raise OSError(f"Could not download {path.name}: {exc}") from exc
    if size or digest.hexdigest() != expected:
        raise ValueError(f"{path.name} failed {algorithm.upper()} verification.")
    return path


def _fingerprint(folder, files):
    """Hash sorted relative names, each followed by NUL and its SHA-256 bytes."""
    result = hashlib.sha256()
    for name in sorted(path.relative_to(folder).as_posix() for path in files):
        digest = hashlib.sha256()
        with (folder / name).open("rb") as source:
            while chunk := source.read(1024 * 1024):
                digest.update(chunk)
        result.update(name.encode("utf-8") + b"\0" + digest.digest())
    return result.hexdigest()


def _verify_runtime(folder):
    # Include the executable, every DLL and the top-level firmware in share.
    exe = folder / _EXE
    if exe.is_file() and (folder / "share").is_dir():
        files = [exe, *folder.glob("*.dll"), *(p for p in folder.glob("share/*") if p.is_file())]
        if _fingerprint(folder, files) == _RUNTIME_SHA256:
            return exe
    raise ValueError("Portable QEMU is incomplete or differs from the pinned build. "
                     "Choose an empty destination for setup.")


def _extract(tool, archive, output, *members):
    try:
        result = subprocess.run(
            [str(tool), "x", "-y", f"-o{output}", str(archive), *members],
            cwd=archive.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=240, shell=False,
        )
    except subprocess.TimeoutExpired:
        raise OSError(f"7-Zip timed out extracting {archive.name}.") from None
    if result.returncode:
        raise OSError(f"7-Zip could not extract {archive.name} (exit code {result.returncode}).")


def _stage(work):
    opener = build_opener(_ReleaseRedirects)
    try:
        with opener.open(_QEMU + ".sha512", timeout=60) as response:
            published = response.read(512)
    except (OSError, http.client.HTTPException) as exc:
        raise OSError(f"Could not download the QEMU checksum: {exc}") from exc
    url, _, _, sha512 = _PACKAGE
    filename = url.rsplit("/", 1)[1]
    if len(published) == 512 or published.split() != [sha512.encode("ascii"), filename.encode("ascii")]:
        raise ValueError("The published QEMU SHA512 does not match the pinned release.")
    bootstrap = _download(opener, work, *_BOOTSTRAP)
    seven_zip = _download(opener, work, *_SEVEN_ZIP)
    package = _download(opener, work, *_PACKAGE)

    # Treat both installers as archives. Only the verified extractors run.
    tools = work / "tools"
    _extract(bootstrap, seven_zip, tools, "7z.exe", "7z.dll")
    if _fingerprint(tools, [tools / "7z.exe", tools / "7z.dll"]) != _TOOLS_SHA256:
        raise ValueError("Extracted 7-Zip files failed SHA256 verification.")
    runtime = work / "runtime"
    _extract(tools / "7z.exe", package, runtime, _EXE, "*.dll", r"share\*")
    _verify_runtime(runtime)
    return runtime


def _has_directory(destination):
    try:
        info = destination.lstat()
    except FileNotFoundError:
        return False
    # An empty Windows junction must never be removed during publication.
    if (not stat.S_ISDIR(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Choose a regular directory for portable QEMU.")
    return True


def install_windows_qemu(destination: Path) -> Path:
    """Return the absolute executable path. Never overwrite a nonempty directory."""
    if not _WINDOWS_X64:
        raise ValueError("Portable QEMU setup requires Windows x64.")
    destination = Path(os.path.abspath(destination))
    if _has_directory(destination) and any(destination.iterdir()):
        return _verify_runtime(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".qemu-", dir=destination.parent) as temp:
        runtime = _stage(Path(temp))
        # Windows rename needs an absent target. rmdir only removes an empty folder.
        if _has_directory(destination) and not any(destination.iterdir()):
            destination.rmdir()
        try:
            runtime.rename(destination)
        except OSError:
            # Another setup may have completed while this one was downloading.
            if _has_directory(destination) and any(destination.iterdir()):
                return _verify_runtime(destination)
            raise
    return destination / _EXE
