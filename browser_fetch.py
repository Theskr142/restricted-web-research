# SPDX-License-Identifier: GPL-2.0-or-later
"""Host-side HTTPS transport for one disposable browser session."""
from dataclasses import dataclass
import http.client
from io import BytesIO
import ssl
from threading import Lock
from urllib.parse import quote, urljoin, urlsplit
import zlib

import page_reader
import research
from research import ResearchError


MIB = 1024 * 1024
DOCUMENT_BYTES = 5 * MIB
PDF_BYTES = 12 * MIB
ASSET_BYTES = 2 * MIB
TOTAL_BYTES = 24 * MIB
MAX_REQUESTS = 48

IMAGES = ("image/png", "image/jpeg", "image/webp", "image/avif", "image/gif")
TEXT = ("text/html", "application/xhtml+xml", *research.TEXT_DOCUMENTS)
DOCUMENT = (*TEXT, "application/pdf", *IMAGES)
DATA = ("application/json", *(media for media in TEXT if media != "application/json"))
ASSETS = {
    "script": ("text/javascript", "application/javascript", "application/x-javascript",
               "text/ecmascript", "application/ecmascript"),
    "stylesheet": ("text/css",),
    "image": (*IMAGES, "image/svg+xml", "image/x-icon"),
    "font": ("font/woff", "font/woff2", "font/ttf", "font/otf", "application/font-woff",
             "application/x-font-woff", "application/x-font-ttf", "application/font-sfnt"),
    "fetch": DATA,
    "xhr": DATA,
}


@dataclass(frozen=True, slots=True)
class Resource:
    url: str
    media: str
    charset: str | None
    body: bytes
    redirects: int


def _redirect(url, host, target):
    if not target or not target.isascii() or any(ord(c) < 32 for c in target):
        raise ResearchError("The site returned an unusable redirect.")
    moved = urlsplit(urljoin(url, target))
    # Try the HTTPS spelling of a legacy move only on the current host.
    if moved.scheme == "http" and moved.netloc.lower() == host:
        moved = moved._replace(scheme="https")
    return moved._replace(fragment="").geturl()


def _decode_gzip(body, limit):
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        decoded = decoder.decompress(body, limit + 1)
    except zlib.error:
        raise ResearchError("The site returned invalid gzip data.") from None
    if len(decoded) > limit:
        raise ResearchError("The decompressed resource exceeds its size limit.")
    if not decoder.eof or decoder.unused_data:
        raise ResearchError("The site returned incomplete or unsupported gzip data.")
    return decoded


class Fetcher:
    """One document and its same-origin assets, with shared transfer limits."""

    def __init__(self):
        self.requests = 0
        self.bytes_received = 0
        self._host = None
        self._context = None
        self._lock = Lock()
        self._connection = None

    def close(self):
        """Release the one asset connection, including after a canceled view."""
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    def document(self, url):
        with self._lock:
            if self._host is not None:
                raise ResearchError("Start a new browser session to read another document.")
            resource = self._fetch(url, None)
            self._host = urlsplit(resource.url).hostname
            return resource

    def asset(self, url, kind):
        with self._lock:
            if self._host is None:
                raise ResearchError("Read a document before requesting its assets.")
            if not isinstance(kind, str) or kind not in ASSETS:
                raise ResearchError("Unsupported browser resource type.")
            return self._fetch(url, kind)

    def _fetch(self, url, kind):
        try:
            return self._get(url, kind)
        except ssl.SSLError:
            raise ResearchError("Could not establish a trusted HTTPS connection to the site.") from None
        except TimeoutError:
            raise ResearchError("The site took too long to respond. Try again later.") from None
        except (OSError, http.client.HTTPException):
            raise ResearchError("Could not reach the site or finish reading the response.") from None
        except (ValueError, RecursionError):
            raise ResearchError("The site returned an invalid response or redirect.") from None

    def _get(self, url, kind):
        accepted = DOCUMENT if kind is None else ASSETS[kind]
        headers = {"User-Agent": page_reader.USER_AGENT, "Accept": ", ".join(accepted),
                   "Accept-Encoding": "gzip, identity", "Connection": "close" if kind is None else "keep-alive"}
        for redirects in range(research.PAGE_REDIRECTS + 1):
            try:
                parts = research.page_url(url)
            except ValueError:
                if redirects:
                    raise ResearchError("The site redirected to an unsupported URL.") from None
                raise ResearchError("Use a public HTTPS domain name on the standard port.") from None
            if not redirects:
                first_host = parts.hostname
            # page_url already requires HTTPS and the default port.
            if kind is None:
                if not research.same_site(first_host, parts.hostname):
                    raise ResearchError("The document redirected to a different site.")
            elif parts.hostname != self._host:
                raise ResearchError("Browser assets must use the document's exact origin.")
            if self.requests >= MAX_REQUESTS:
                raise ResearchError("The browser session reached its request limit.")
            if self.bytes_received >= TOTAL_BYTES:
                raise ResearchError("The browser session reached its transfer limit.")
            path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
            if parts.query:
                path += "?" + quote(parts.query, safe="/?%:@!$&'()*+,;=-._~")
            if self._context is None:
                self._context = ssl.create_default_context()
            # Only fully consumed responses on the fixed, checked asset origin
            # can leave a connection available. A new view has a new Fetcher.
            connection, self._connection = self._connection, None
            if connection is None:
                connection = page_reader.PageConnection(parts.hostname, timeout=page_reader.SOCKET_TIMEOUT,
                                                         context=self._context)
            try:
                self.requests += 1
                connection.request("GET", path, headers=headers)
                with connection.getresponse() as response:
                    if response.status in page_reader.REDIRECTS:
                        url = _redirect(url, parts.hostname, response.headers.get("Location"))
                        continue
                    if response.status == 429:
                        raise ResearchError("The site reported a request limit. Try again later.")
                    if response.status != 200:
                        raise ResearchError(f"The site returned HTTP {response.status}.")
                    media, body = self._body(response, kind, accepted)
                    resource = Resource(url.partition("#")[0], media, response.headers.get_content_charset(),
                                        body, redirects)
                    reusable = kind is not None and response.will_close is False
                if reusable:
                    self._connection = connection
                return resource
            finally:
                if self._connection is not connection:
                    connection.close()
        raise ResearchError("Too many redirects. Choose a direct public link.")

    def _body(self, response, kind, accepted):
        headers = response.headers
        media = headers.get("Content-Type", "").partition(";")[0].strip().lower()
        structured_text = kind in (None, "fetch", "xhr") and research.plain_document(media)
        if media not in accepted and not structured_text:
            raise ResearchError("The response has an unsupported media type for this resource.")
        if headers.get_content_disposition() == "attachment" and media != "application/pdf":
            raise ResearchError("The site returned an attachment instead of an inline resource.")
        encoding = headers.get("Content-Encoding", "identity").strip().lower()
        if encoding not in ("identity", "gzip"):
            raise ResearchError("The site used an unsupported content encoding.")
        if headers.get("Transfer-Encoding", "chunked").strip().lower() != "chunked":
            raise ResearchError("The site used an unsupported transfer encoding.")
        limit = ASSET_BYTES if kind is not None else DOCUMENT_BYTES
        if media == "application/pdf":
            limit = PDF_BYTES
        remaining = TOTAL_BYTES - self.bytes_received
        length = headers.get("Content-Length")
        if length is not None:
            if not length.isascii() or not length.isdecimal():
                raise ResearchError("The site returned an invalid content length.")
            length = int(length)
            if length > remaining:
                raise ResearchError("The response exceeds the session's remaining transfer limit.")
            if length > limit:
                raise ResearchError(f"The resource exceeds its {limit // MIB} MiB size limit.")
        body = self._read(response, min(limit + 1, remaining))
        if len(body) > limit:
            raise ResearchError(f"The resource exceeds its {limit // MIB} MiB size limit.")
        if length is not None and len(body) != length:
            raise ResearchError("The site sent an incomplete response.")
        if length is None and len(body) == remaining:
            # Without a length there is no room to check for another byte.
            raise ResearchError("The browser session reached its transfer limit.")
        if encoding == "gzip":
            body = _decode_gzip(body, limit)
        if media == "application/pdf" and not body.startswith(b"%PDF-"):
            raise ResearchError("The response is missing the PDF header.")
        if kind is None and not body:
            raise ResearchError("The site returned an empty document.")
        return media, body

    def _read(self, response, maximum):
        # read1 preserves bytes already received if a later HTTP chunk is cut short.
        data = BytesIO()
        while data.tell() < maximum:
            try:
                chunk = response.read1(min(64 * 1024, maximum - data.tell()))
            except http.client.IncompleteRead as exc:
                self.bytes_received += len(exc.partial)
                raise ResearchError("The site sent an incomplete response.") from None
            if not chunk:
                break
            self.bytes_received += len(chunk)
            data.write(chunk)
        return data.getvalue()
