# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline browser transport tests using synthetic HTTP responses."""
from email.message import Message
import gzip
import http.client
import io
import ssl
import unittest
from unittest.mock import MagicMock, patch

import browser_fetch as browser
import page_reader
from research import ResearchError


URL = "https://example.org/news"


def reply(body=b"News", media="text/html", status=200, **headers):
    response = MagicMock(status=status)
    response.__enter__.return_value = response
    response.headers = Message()
    response.headers["Content-Type"] = media
    for name, value in headers.items():
        response.headers[name.replace("_", "-")] = str(value)
    response.read1.side_effect = io.BytesIO(body).read1
    return response


class BrowserFetchTests(unittest.TestCase):
    def setUp(self):
        connection = patch.object(page_reader, "PageConnection")
        self.connection = connection.start()
        self.addCleanup(connection.stop)
        context = patch.object(ssl, "create_default_context")
        context.start()
        self.addCleanup(context.stop)
        self.client = self.connection.return_value
        self.fetcher = browser.Fetcher()

    def respond(self, *responses):
        self.client.getresponse.side_effect = responses

    def test_document_follows_moves_and_preserves_the_utf8_request_target(self):
        first = reply(status=301, Location="https://WWW.example.org/old")
        second = reply(status=302, Location="http://www.example.org/today#here")
        self.respond(first, second, reply(b"Story", "Text/HTML; charset=UTF-8"))
        doc = self.fetcher.document(URL + "/雪?q=été%20day#latest")
        self.assertEqual(doc, browser.Resource("https://www.example.org/today", "text/html",
                                               "utf-8", b"Story", 2))
        self.assertEqual((self.fetcher.requests, self.fetcher.bytes_received), (3, 5))
        self.assertEqual(self.client.close.call_count, 3)
        self.assertEqual([call.args[0] for call in self.connection.call_args_list],
                         ["example.org", "www.example.org", "www.example.org"])
        calls = self.client.request.call_args_list
        self.assertEqual([call.args for call in calls],
                         [("GET", "/news/%E9%9B%AA?q=%C3%A9t%C3%A9%20day"), ("GET", "/old"), ("GET", "/today")])
        for call in calls:
            self.assertEqual(set(call.kwargs["headers"]), {"User-Agent", "Accept", "Accept-Encoding", "Connection"})
        first.read1.assert_not_called()
        second.read1.assert_not_called()

    def test_document_formats_and_inline_pdf(self):
        for media, body in (("application/xhtml+xml", b"<html/>"), ("text/plain", b"Text"),
                            ("image/png", b"\x89PNG\r\n\x1a\n"), ("image/jpeg", b"\xff\xd8\xff"),
                            ("image/webp", b"RIFF0000WEBP"), ("application/pdf", b"%PDF-1.7\n%%EOF")):
            with self.subTest(media=media):
                disposition = "attachment; filename=report.pdf" if media == "application/pdf" else "inline"
                self.respond(reply(body, media, Content_Disposition=disposition))
                doc = browser.Fetcher().document(URL + "#section")
                self.assertEqual((doc.url, doc.media, doc.charset, doc.body), (URL, media, None, body))

    def test_unusable_documents_produce_diagnostics(self):
        for item, reason in ((reply(b""), "empty document"), (reply(media="application/octet-stream"), "media type"),
                             (reply(Content_Disposition="attachment"), "attachment"),
                             (reply(media="application/pdf", Content_Disposition="attachment"), "PDF header"),
                             (reply(status=404), "HTTP 404"), (reply(status=429), "request limit"),
                             (reply(status=302), "redirect"), (reply(Content_Encoding="br"), "encoding")):
            with self.subTest(reason=reason), self.assertRaisesRegex(ResearchError, reason):
                self.respond(item)
                self.fetcher.document(URL)

    def test_assets_use_the_final_origin_and_their_own_media_types(self):
        with self.assertRaisesRegex(ResearchError, "before"):
            self.fetcher.asset(URL, "stylesheet")
        self.respond(reply(status=302, Location="https://www.example.org/"), reply())
        self.fetcher.document(URL)
        with self.assertRaisesRegex(ResearchError, "another document"):
            self.fetcher.document(URL)
        with self.assertRaisesRegex(ResearchError, "origin"):
            self.fetcher.asset(URL, "image")
        self.assertEqual(self.fetcher.requests, 2)
        for kind, media in (("stylesheet", "text/css"), ("image", "image/png"),
                            ("script", "application/javascript"), ("font", "font/woff2"),
                            ("fetch", "application/geo+json"), ("xhr", "application/json")):
            with self.subTest(kind=kind):
                self.respond(reply(b"Data", media))
                result = self.fetcher.asset("https://WWW.example.org:443/static", kind)
                self.assertEqual((result.media, result.body), (media, b"Data"))
        self.assertEqual((self.fetcher.requests, self.fetcher.bytes_received), (8, 28))

    def test_asset_redirects_and_wrong_media(self):
        self.respond(reply(), reply(status=307, Location="/static/app.css"),
                     reply(b"body {}", "text/css"), reply(status=301, Location="https://www.example.org/style"),
                     reply(media="text/html"))
        self.fetcher.document(URL)
        style = self.fetcher.asset(URL + ".css", "stylesheet")
        self.assertEqual((style.url, style.redirects), ("https://example.org/static/app.css", 1))
        with self.assertRaisesRegex(ResearchError, "origin"):
            self.fetcher.asset(URL, "stylesheet")
        with self.assertRaisesRegex(ResearchError, "media type"):
            self.fetcher.asset(URL, "script")
        self.assertEqual(self.fetcher.requests, 5)

    def test_completed_asset_requests_share_a_connection_for_one_view_only(self):
        one, two = reply(b"a", "text/css"), reply(b"b", "text/css")
        one.will_close = two.will_close = False
        self.respond(reply(), one, two)
        self.fetcher.document(URL)
        self.assertEqual(self.fetcher.asset(URL + "/one.css", "stylesheet").body, b"a")
        self.assertEqual(self.fetcher.asset(URL + "/two.css", "stylesheet").body, b"b")
        self.assertEqual((self.connection.call_count, self.client.request.call_count), (2, 3))
        self.assertEqual(self.client.close.call_count, 1)
        self.fetcher.close()
        self.fetcher.close()
        self.assertEqual(self.client.close.call_count, 2)

    def test_closed_or_failed_response_does_not_reuse_an_asset_connection(self):
        first, second = reply(b"a", "text/css"), reply(b"b", "text/css")
        first.will_close = True
        second.will_close = False
        self.respond(reply(), first, second, OSError(), reply(b"c", "text/css"))
        self.fetcher.document(URL)
        self.fetcher.asset(URL + "/one.css", "stylesheet")
        self.fetcher.asset(URL + "/two.css", "stylesheet")
        with self.assertRaises(ResearchError):
            self.fetcher.asset(URL + "/three.css", "stylesheet")
        self.assertEqual(self.fetcher.asset(URL + "/four.css", "stylesheet").body, b"c")
        self.assertEqual((self.connection.call_count, self.client.request.call_count), (4, 5))
        self.assertEqual(self.client.close.call_count, 4)

    def test_redirect_chain_has_its_own_limit(self):
        self.respond(*(reply(status=308, Location="/next") for _ in range(4)))
        with self.assertRaisesRegex(ResearchError, "Too many redirects"):
            self.fetcher.document(URL)
        self.assertEqual((self.fetcher.requests, self.fetcher.bytes_received), (4, 0))

    @patch.object(browser, "MAX_REQUESTS", 3)
    def test_request_limit_counts_redirects_and_failed_responses(self):
        self.respond(reply(), reply(status=302, Location="/image"), reply(status=404))
        self.fetcher.document(URL)
        with self.assertRaisesRegex(ResearchError, "HTTP 404"):
            self.fetcher.asset(URL, "image")
        with self.assertRaisesRegex(ResearchError, "request limit"):
            self.fetcher.asset(URL, "image")
        self.assertEqual(self.client.request.call_count, 3)

    def test_body_limits_apply_before_and_during_read(self):
        for media, limit in (("text/html", 5), ("application/pdf", 12)):
            header = reply(media=media, Content_Length=limit * 1024 * 1024 + 1)
            self.respond(header)
            with self.assertRaisesRegex(ResearchError, f"{limit} MiB"):
                self.fetcher.document(URL)
            header.read1.assert_not_called()
        count = 2 * 1024 * 1024
        self.respond(reply(), reply(b"a" * count, "text/css"), reply(b"b" * (count + 2), "text/css"))
        self.fetcher.document(URL)
        self.assertEqual(len(self.fetcher.asset(URL, "stylesheet").body), count)
        with self.assertRaisesRegex(ResearchError, "2 MiB"):
            self.fetcher.asset(URL, "stylesheet")
        self.assertEqual(self.fetcher.bytes_received, 4 + count * 2 + 1)

    @patch.object(browser, "TOTAL_BYTES", 8)
    def test_exact_session_budget_and_declared_lengths(self):
        large = reply(b"extra", "text/plain", Content_Length=5)
        self.respond(reply(), large, reply(b"data", "text/plain", Content_Length=4))
        self.fetcher.document(URL)
        with self.assertRaisesRegex(ResearchError, "transfer limit"):
            self.fetcher.asset(URL, "fetch")
        large.read1.assert_not_called()
        self.assertEqual(self.fetcher.asset(URL, "fetch").body, b"data")
        with self.assertRaisesRegex(ResearchError, "transfer limit"):
            self.fetcher.asset(URL, "fetch")
        self.assertEqual((self.fetcher.requests, self.fetcher.bytes_received), (3, 8))

    @patch.object(browser, "TOTAL_BYTES", 7)
    def test_unknown_length_never_reads_beyond_the_session_budget(self):
        response = reply(b"longer", "text/plain", Transfer_Encoding="chunked")
        self.respond(reply(), response)
        self.fetcher.document(URL)
        with self.assertRaisesRegex(ResearchError, "transfer limit"):
            self.fetcher.asset(URL, "xhr")
        response.read1.assert_called_once_with(3)
        self.assertEqual(self.fetcher.bytes_received, 7)

    def test_gzip_counts_received_bytes_and_limits_the_decoded_body(self):
        data = b"News" * 200
        encoded = gzip.compress(data)
        self.respond(reply(encoded, Content_Encoding="GZip", Content_Length=len(encoded)),
                     reply(encoded, "text/plain", Content_Encoding="gzip"),
                     reply(encoded[:-3], "text/plain", Content_Encoding="gzip"))
        self.assertEqual(self.fetcher.document(URL).body, data)
        self.assertEqual(self.fetcher.bytes_received, len(encoded))
        with patch.object(browser, "ASSET_BYTES", len(data) - 1), self.assertRaisesRegex(ResearchError, "size"):
            self.fetcher.asset(URL, "fetch")
        with self.assertRaisesRegex(ResearchError, "incomplete"):
            self.fetcher.asset(URL, "fetch")
        self.assertEqual(self.fetcher.bytes_received, 3 * len(encoded) - 3)

    def test_partial_transfers_are_counted(self):
        interrupted = reply()
        interrupted.read1.side_effect = http.client.IncompleteRead(b"half", 4)
        self.respond(reply(b"short", Content_Length=10), interrupted)
        for _ in range(2):
            with self.assertRaisesRegex(ResearchError, "incomplete"):
                self.fetcher.document(URL)
        self.assertEqual(self.fetcher.bytes_received, 9)

    def test_http_chunk_ending_early_still_counts_the_bytes_delivered(self):
        stream = MagicMock()
        stream.makefile.return_value = io.BytesIO(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nTransfer-Encoding: chunked\r\n\r\n"
            b"4\r\nNews\r\n4\r\nMr")
        response = http.client.HTTPResponse(stream)
        response.begin()
        self.respond(response)
        with self.assertRaisesRegex(ResearchError, "incomplete"):
            self.fetcher.document(URL)
        self.assertEqual(self.fetcher.bytes_received, 6)

    def test_connections_close_on_transport_errors(self):
        self.respond(TimeoutError("site details"), ssl.SSLError("site details"), OSError("site details"))
        for reason in ("too long", "HTTPS", "reach"):
            with self.assertRaisesRegex(ResearchError, reason) as caught:
                self.fetcher.document(URL)
            self.assertNotIn("site details", str(caught.exception))
        self.assertEqual(self.client.close.call_count, 3)


if __name__ == "__main__":
    unittest.main()
