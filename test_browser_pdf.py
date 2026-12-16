# SPDX-License-Identifier: GPL-2.0-or-later
"""Synthetic, offline PDF checks. Linux integration also exercises real Poppler."""
import base64
import os
from pathlib import Path
import struct
import subprocess
import sys
import unittest
from unittest.mock import patch

import browser_pdf


def _document(*pages):
    """Assemble a small classic PDF with byte-accurate stream and xref offsets."""
    kids = b" ".join(b"%d 0 R" % (5 + 2 * i) for i in range(len(pages)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(pages)),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Title (Offline PDF sample) >>",
    ]
    for content in pages:
        objects.extend([
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % (len(objects) + 2),
            b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content),
        ])
    data = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(b"%d 0 obj\n%s\nendobj\n" % (number, obj))
    xref = len(data)
    size = len(offsets) + 1
    data.extend(b"xref\n0 %d\n0000000000 65535 f \n" % size)
    for offset in offsets:
        data.extend(b"%010d 00000 n \n" % offset)
    data.extend(b"trailer\n<< /Root 1 0 R /Info 4 0 R /Size %d >>\nstartxref\n%d\n%%%%EOF\n" % (size, xref))
    return bytes(data)


def sample_pdf() -> bytes:
    return _document(b"BT /F1 18 Tf 72 720 Td (First page) Tj ET",
                     b"BT /F1 18 Tf 72 720 Td (Second page) Tj ET")


class PdfTests(unittest.TestCase):
    pixel = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4"
                             "nGNIK+8AAAKsAWZyOF2nAAAAAElFTkSuQmCC")

    def setUp(self):
        self.body = sample_pdf()
        self.info = b"Title: Sample: title\nPages: 2\nEncrypted: no\n"
        self.text = "  Snow 雪\nA   B\n\f".encode()
        self.images = [self.pixel]
        fake = patch.object(browser_pdf.subprocess, "run", side_effect=self.convert)
        self.addCleanup(fake.stop)
        self.run_tool = fake.start()

    def convert(self, args, *, cwd, stdout, stderr, stdin, timeout, preexec_fn, env):
        self.assertEqual((cwd / "document.pdf").read_bytes(), self.body)
        self.assertEqual((stderr, stdin), (subprocess.DEVNULL, subprocess.DEVNULL))
        self.assertEqual(env["TMPDIR"], str(cwd))
        self.assertTrue(0 < timeout <= 20)
        self.assertIs(preexec_fn, browser_pdf._limit_child)
        if args[0] == "/usr/bin/pdfinfo":
            stdout.write(self.info)
        elif args[0] == "/usr/bin/pdftotext":
            stdout.write(self.text)
        else:
            self.assertEqual(args[0], "/usr/bin/pdftoppm")
            (cwd / (args[-1] + ".png")).write_bytes(self.images.pop(0))
        return subprocess.CompletedProcess(args, 0)

    def test_exact_page_text_image_and_shared_deadline(self):
        with patch.object(browser_pdf, "time") as clock:
            clock.monotonic.side_effect = [100, 101, 105, 117, 118]
            data = browser_pdf.render_pdf(self.body, 2, True)
        self.assertEqual(data, {"title": "Sample: title", "text": "  Snow 雪\nA   B", "page_number": 2,
                                "limited": False, "page_count": 2, "image": base64.b64encode(self.pixel).decode("ascii")})
        calls = self.run_tool.call_args_list
        self.assertEqual([c.kwargs["timeout"] for c in calls], [19, 15, 3])
        for call in calls[1:]:
            args = call.args[0]
            self.assertEqual(args[args.index("-f") + 1], "2")
            self.assertEqual(args[args.index("-l") + 1], "2")
        self.assertFalse(calls[0].kwargs["cwd"].exists())

    def test_deadline_prevents_starting_another_converter(self):
        with patch.object(browser_pdf, "time") as clock:
            clock.monotonic.side_effect = [100, 101, 119, 121]
            with self.assertRaisesRegex(ValueError, "timed out"):
                browser_pdf.render_pdf(self.body, 1, True)
        self.assertEqual(self.run_tool.call_count, 2)
        self.assertFalse(self.run_tool.call_args.kwargs["cwd"].exists())

    def test_text_limits_count_characters_and_skip_image(self):
        self.info = ("Title: " + "é" * 300 + "\nPages: 2\nEncrypted: no\n").encode()
        self.text = ("🌍" * 512_001).encode()
        page = browser_pdf.render_pdf(self.body, 1, False)
        self.assertEqual(page["title"], "é" * 240)
        self.assertEqual(page["text"], "🌍" * 512_000)
        self.assertTrue(page["limited"])
        self.assertIsNone(page["image"])
        self.assertEqual(self.run_tool.call_count, 2)

    def test_invalid_input_and_out_of_range_page(self):
        for page in (0, -1, True, 1.5):
            with self.subTest(page=page), self.assertRaises(ValueError):
                browser_pdf.render_pdf(self.body, page, False)
        for body in (b"invalid", self.body.ljust(browser_pdf.MAX_BODY + 1)):
            with self.subTest(size=len(body)), self.assertRaises(ValueError):
                browser_pdf.render_pdf(body, 1, False)
        self.run_tool.assert_not_called()
        with self.assertRaisesRegex(ValueError, "1 to 2"):
            browser_pdf.render_pdf(self.body, 3, True)
        self.assertEqual(self.run_tool.call_count, 1)

    def test_unreadable_and_encrypted_metadata(self):
        for info in (b"Pages: 2\nEncrypted: yes (algorithm:AES-256)", b"Pages: 0\nEncrypted: no",
                     b"Pages: 2", b"Pages: unknown\nEncrypted: no", b"X" * 65537):
            self.info = info
            with self.subTest(info=info[:32]), self.assertRaises(ValueError):
                browser_pdf.render_pdf(self.body, 1, True)

    def test_graphic_page_requires_image(self):
        self.text = b" \t\n\f"
        with self.assertRaisesRegex(ValueError, "screenshot"):
            browser_pdf.render_pdf(self.body, 1, False)
        page = browser_pdf.render_pdf(self.body, 1, True)
        self.assertEqual(page["text"], "")
        self.assertEqual(base64.b64decode(page["image"], validate=True), self.pixel)

    def test_large_image_is_retried_once_and_never_truncated(self):
        large = b"x" * (browser_pdf.MAX_IMAGE + 1)
        self.images = [large, self.pixel]
        page = browser_pdf.render_pdf(self.body, 1, True)
        self.assertEqual(base64.b64decode(page["image"], validate=True), self.pixel)
        renders = [c.args[0] for c in self.run_tool.call_args_list[-2:]]
        self.assertEqual([args[args.index("-scale-to") + 1] for args in renders], ["1280", "800"])
        self.images = [large, large]
        with self.assertRaisesRegex(ValueError, "2 MiB"):
            browser_pdf.render_pdf(self.body, 1, True)
        self.images = [self.pixel[:-1]]
        with self.assertRaisesRegex(ValueError, "render"):
            browser_pdf.render_pdf(self.body, 1, True)

    def test_failure_and_timeout_do_not_expose_diagnostics(self):
        marker = "fixture diagnostic"
        for failure in (OSError(marker), subprocess.TimeoutExpired([marker], 20),
                        subprocess.CompletedProcess([], 1, stderr=marker.encode())):
            self.run_tool.side_effect = [failure]
            with self.subTest(failure=failure), self.assertRaises(ValueError) as error:
                browser_pdf.render_pdf(self.body, 1, False)
            self.assertNotIn(marker, str(error.exception))
            self.assertFalse(self.run_tool.call_args.kwargs["cwd"].exists())


@unittest.skipUnless(sys.platform == "linux" and all(
    os.access("/usr/bin/" + name, os.X_OK) for name in ("pdfinfo", "pdftotext", "pdftoppm")
), "Requires the Linux guest's Poppler tools")
class PopplerTests(unittest.TestCase):
    def test_real_multipage_pdf(self):
        first = browser_pdf.render_pdf(sample_pdf(), 1, False)
        self.assertEqual(first, {"title": "Offline PDF sample", "page_number": 1, "page_count": 2,
                                   "text": "First page", "limited": False, "image": None})
        second = browser_pdf.render_pdf(sample_pdf(), 2, True)
        self.assertEqual(second["text"], "Second page")
        self.assertEqual(second["page_number"], 2)
        image = base64.b64decode(second["image"], validate=True)
        self.assertTrue(image.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertLessEqual(len(image), browser_pdf.MAX_IMAGE)
        self.assertAlmostEqual(max(struct.unpack_from(">II", image, 16)), 1280, delta=1)

    def test_real_graphic_only_page(self):
        body = _document(b"0.5 g 50 60 150 90 re f")
        with self.assertRaisesRegex(ValueError, "no extractable text"):
            browser_pdf.render_pdf(body, 1, False)
        page = browser_pdf.render_pdf(body, 1, True)
        self.assertEqual(page["text"], "")
        self.assertTrue(page["image"])
