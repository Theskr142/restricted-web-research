# SPDX-License-Identifier: GPL-2.0-or-later
"""Read one PDF page with Poppler inside the disposable, offline Linux guest."""
import base64
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import time

MAX_BODY = 12 * 1024 * 1024
MAX_TEXT = 512_000
MAX_IMAGE = 2 * 1024 * 1024
DEADLINE_SECONDS = 20
INVALID = "The PDF is invalid or encrypted."
TIMED_OUT = "PDF processing timed out."


def _limit_child():
    # The guest invokes this module from a single-threaded process. Apply limits
    # only to the converter, respecting any lower limits already in the guest.
    import resource
    for kind, cap in ((resource.RLIMIT_CPU, 12), (resource.RLIMIT_AS, 256 * 1024 * 1024),
                      (resource.RLIMIT_FSIZE, 6 * 1024 * 1024), (resource.RLIMIT_CORE, 0)):
        soft, _ = resource.getrlimit(kind)
        limit = cap if soft == resource.RLIM_INFINITY else min(soft, cap)
        resource.setrlimit(kind, (limit, limit))


def _convert(root, deadline, args, error):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ValueError(TIMED_OUT)
    # Regular files let RLIMIT_FSIZE bound output before Python reads any of it.
    output = root / "output"
    try:
        with output.open("wb") as sink:
            run = subprocess.run(args, cwd=root, stdin=subprocess.DEVNULL, stdout=sink,
                                 stderr=subprocess.DEVNULL, timeout=remaining, preexec_fn=_limit_child,
                                 env={"LC_ALL": "C", "HOME": str(root), "TMPDIR": str(root)})
    except subprocess.TimeoutExpired:
        raise ValueError(TIMED_OUT) from None
    except (OSError, subprocess.SubprocessError, ValueError):
        raise ValueError("The PDF converter is unavailable.") from None
    if run.returncode < 0:
        raise ValueError("PDF processing stopped unexpectedly or exceeded a resource limit.")
    if run.returncode:
        raise ValueError(error)
    return output


def _read(path, limit):
    with path.open("rb") as source:
        return source.read(limit + 1)


def _metadata(root, deadline):
    path = _convert(root, deadline, ["/usr/bin/pdfinfo", "-enc", "UTF-8", "document.pdf"], INVALID)
    data = _read(path, 64 * 1024)
    if len(data) > 64 * 1024:
        raise ValueError("PDF metadata exceeds the size limit.")
    fields = {}
    for line in data.decode("utf-8", "replace").split("\n"):
        key, _, value = line.partition(":")
        if key in ("Title", "Pages", "Encrypted"):
            fields[key] = value.strip()
    if fields.get("Encrypted", "").startswith("yes"):
        raise ValueError("Encrypted PDFs are not supported.")
    if fields.get("Encrypted") != "no" or not re.fullmatch(r"[1-9][0-9]{0,9}", fields.get("Pages", "")):
        raise ValueError(INVALID)
    title = " ".join(fields.get("Title", "").replace("\x00", "").split())[:240]
    return title, int(fields["Pages"])


def _screenshot(root, deadline, selection):
    # High-detail scans can exceed 2 MiB at 1280 pixels. Retry once with a
    # smaller raster and the time remaining from the same page request.
    error = "Could not render this PDF page."
    for size, name in (("1280", "page"), ("800", "small")):
        _convert(root, deadline, ["/usr/bin/pdftoppm", *selection, "-singlefile", "-png",
                                  "-scale-to", size, "document.pdf", name], error)
        try:
            image = _read(root / (name + ".png"), MAX_IMAGE)
        except OSError:
            raise ValueError(error) from None
        if len(image) > MAX_IMAGE:
            continue
        if (len(image) < 45 or not image.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
                or not image.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82")):
            raise ValueError(error)
        width, height = struct.unpack_from(">II", image, 16)
        # Fractional PDF page dimensions can round up by one raster pixel.
        if min(width, height) == 0 or max(width, height) > int(size) + 1:
            raise ValueError(error)
        return base64.b64encode(image).decode("ascii")
    raise ValueError("The PDF page image exceeds the 2 MiB limit.")


def render_pdf(body: bytes, page: int, screenshot: bool) -> dict:
    """Return text and, if requested, a base64 PNG of a single one-based page."""
    if type(page) is not int or page < 1:
        raise ValueError("PDF page numbers start at 1.")
    if type(screenshot) is not bool:
        raise ValueError("Choose true or false for screenshot.")
    if not isinstance(body, bytes) or b"%PDF-" not in body[:1024]:
        raise ValueError(INVALID)
    if len(body) > MAX_BODY:
        raise ValueError("The PDF exceeds the 12 MiB limit.")
    deadline = time.monotonic() + DEADLINE_SECONDS
    try:
        with tempfile.TemporaryDirectory(prefix="pdf-") as folder:
            root = Path(folder)
            (root / "document.pdf").write_bytes(body)
            title, count = _metadata(root, deadline)
            if page > count:
                raise ValueError(f"Choose a PDF page from 1 to {count}.")
            selection = ["-f", str(page), "-l", str(page)]
            path = _convert(root, deadline, ["/usr/bin/pdftotext", *selection, "-layout", "-nopgbrk",
                                             "-enc", "UTF-8", "document.pdf", "-"],
                            "Could not extract text from this PDF page.")
            raw = _read(path, 4 * MAX_TEXT)
            text = raw.decode("utf-8", "replace").replace("\x00", "").strip("\r\n\f")
            limited = len(raw) > 4 * MAX_TEXT or len(text) > MAX_TEXT
            text = text[:MAX_TEXT]
            if not text.strip():
                if not screenshot:
                    raise ValueError("This PDF page has no extractable text. Request a screenshot to view it.")
                text = ""
            image = _screenshot(root, deadline, selection) if screenshot else None
        if time.monotonic() > deadline:
            raise ValueError(TIMED_OUT)
        return {"title": title, "text": text, "limited": limited,
                "page_number": page, "page_count": count, "image": image}
    except OSError:
        raise ValueError("Could not read or write temporary PDF files.") from None
