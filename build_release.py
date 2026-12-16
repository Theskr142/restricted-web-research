# SPDX-License-Identifier: GPL-2.0-or-later
"""Build a portable ZIP and its SHA-256 file using only Python."""
from hashlib import sha256
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo

from research import VERSION

ROOT = Path(__file__).resolve().parent
NAME = f"restricted-web-research-{VERSION}"
# Include the source, tests and builder. Never package a working directory wholesale.
FILES = (
    "README.md", "LICENSE", "CHANGELOG.md",
    "research.py", "win_worker.py", "result.schema.json", "mwmbl_search.py", "test_mwmbl.py",
    "page_reader.py", "test_page_reader.py",
    "BROWSER.md", "browser_app.py", "setup_browser.py", "browser_qemu.py", "browser_vm.py",
    "browser_worker.py", "browser_fetch.py", "browser_guest.py", "browser_chromium.py",
    "browser_dom.js", "browser_pdf.py",
    "test_browser_app.py", "test_browser_chromium.py", "test_browser_cli.py", "test_browser_dom.py",
    "test_browser_fetch.py", "test_browser_mcp.py", "test_browser_pdf.py", "test_browser_qemu.py",
    "test_browser_vm.py", "test_browser_worker.py", "test_setup_browser.py", "test_interactive.py",
    "research_mcp.py", "requirements-mcp.txt", "MCP.md", "test_mcp.py", "test_posix.py",
    "build_release.py", "test_cli.py", "test_contract.py", "test_example.py",
    "test_integration.py", "test_research.py", "test_release.py", "test_worker.py",
)


def build(destination):
    """Create a complete bundle before replacing any previous build."""
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    archive = destination / f"{NAME}.zip"
    checksum = destination / f"{archive.name}.sha256"
    with TemporaryDirectory(dir=destination) as scratch:
        staged = Path(scratch) / archive.name
        with ZipFile(staged, "w") as bundle:
            for filename in FILES:
                # All inputs are text. Fix timestamps, mode and line endings so
                # the same sources produce identical bytes on different hosts.
                info = ZipInfo(f"{NAME}/{filename}")
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                bundle.writestr(info, (ROOT / filename).read_bytes().replace(b"\r\n", b"\n"))
        digest = sha256(staged.read_bytes()).hexdigest()
        sidecar = Path(scratch) / checksum.name
        sidecar.write_bytes(f"{digest}  {archive.name}\n".encode("ascii"))
        # Windows may allow replacing the ZIP while an open checksum is locked.
        # Keep the old ZIP available until the matching checksum is in place.
        previous = Path(scratch) / "previous.zip"
        if archive.exists():
            copyfile(archive, previous)
        staged.replace(archive)
        try:
            sidecar.replace(checksum)
        except OSError:
            if previous.exists():
                previous.replace(archive)
            else:
                archive.unlink(missing_ok=True)
            raise
    return archive, checksum


if __name__ == "__main__":
    for path in build(ROOT / "dist"):
        print(path.relative_to(ROOT))
