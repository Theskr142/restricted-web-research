# SPDX-License-Identifier: GPL-2.0-or-later
"""Internal worker for a single, explicitly requested public HTTPS page."""
from hashlib import sha256
from html.parser import HTMLParser
import http.client
import ipaddress
import json
from pathlib import Path
import re
import socket
import ssl
import sys
from urllib.parse import quote, urljoin, urlsplit

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import research


USER_AGENT = f"RestrictedWebResearch/{research.VERSION} (+https://github.com/Theskr142/restricted-web-research)"
HEADERS = {"User-Agent": USER_AGENT, "Accept": ", ".join(("text/html", "application/xhtml+xml", *research.TEXT_DOCUMENTS)),
           "Accept-Encoding": "identity", "Connection": "close"}
REDIRECTS = {301, 302, 303, 307, 308}
SOCKET_TIMEOUT = 8
# Apply consistent, conservative exclusions across supported Python versions.
SPECIAL_V4 = tuple(map(ipaddress.ip_network, ("192.0.0.0/24", "192.88.99.0/24")))
GLOBAL_V6 = ipaddress.ip_network("2000::/3")
SPECIAL_V6 = tuple(map(ipaddress.ip_network, ("2001::/23", "2002::/16", "3fff::/20")))


def public_address(address):
    ip = ipaddress.ip_address(address)
    if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_link_local or ip.is_loopback:
        return False
    if ip.version == 4:
        return not any(ip in subnet for subnet in SPECIAL_V4)
    return ip in GLOBAL_V6 and not any(ip in subnet for subnet in SPECIAL_V6)


def public_endpoints(host):
    # An absolute DNS name avoids appending the machine's search domains.
    records = socket.getaddrinfo(host + ".", 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    endpoints = []
    for family, _, _, _, address in records:
        if (family not in (socket.AF_INET, socket.AF_INET6) or address[1] != 443
                or not public_address(address[0])):
            raise research.ResearchError("This host did not resolve exclusively to public web addresses.")
        endpoints.append((family, address))
    if not endpoints:
        raise research.ResearchError("Could not resolve the page host.")
    return endpoints


class PageConnection(http.client.HTTPSConnection):
    """Connect to a checked address, keeping the original host for HTTP and TLS."""

    def connect(self):
        last = None
        for family, address in public_endpoints(self.host):
            raw = None
            try:
                raw = socket.socket(family, socket.SOCK_STREAM, socket.IPPROTO_TCP)
                raw.settimeout(self.timeout)
                raw.connect(address)
            except OSError as exc:
                if raw is not None:
                    raw.close()
                last = exc
                continue
            try:
                self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
            finally:
                raw.close()  # wrap_socket takes ownership on success.
            return
        raise last


def read_body(response):
    headers = response.headers
    media = headers.get("Content-Type", "").partition(";")[0].strip().lower()
    if media not in ("text/html", "application/xhtml+xml") and not research.plain_document(media):
        raise research.ResearchError("Choose HTML or a supported text document. Use --browse for a PDF.")
    if headers.get_content_disposition() == "attachment":
        raise research.ResearchError("This response is a file attachment. Choose a public text page.")
    if headers.get("Content-Encoding", "identity").strip().lower() != "identity":
        raise research.ResearchError("The site returned compressed data despite a request for plain content.")
    if headers.get("Transfer-Encoding", "chunked").strip().lower() != "chunked":
        raise research.ResearchError("The site used an unsupported transfer encoding.")
    length = headers.get("Content-Length")
    if length is not None:
        if not length.isascii() or not length.isdecimal():
            raise ValueError
        length = int(length)
        if length > research.PAGE_BYTES:
            raise research.ResearchError("The page exceeds the 2 MiB download limit.")
    body = response.read(research.PAGE_BYTES + 1)
    if len(body) > research.PAGE_BYTES:
        raise research.ResearchError("The page exceeds the 2 MiB download limit.")
    if length is not None and len(body) != length:
        raise research.ResearchError("The site sent an incomplete page. Try again later.")
    return media, headers.get_content_charset(), body


def fetch(url):
    first_host = research.page_url(url).hostname
    url = url.partition("#")[0]
    context = ssl.create_default_context()
    for redirects in range(research.PAGE_REDIRECTS + 1):
        try:
            parts = research.page_url(url)
        except ValueError as exc:
            raise research.ResearchError("The site redirected to an unsupported URL.") from exc
        if not research.same_site(first_host, parts.hostname):
            raise research.ResearchError("The site redirected to a different host. Choose that source separately.")
        path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
        if parts.query:
            path += "?" + quote(parts.query, safe="/?%:@!$&'()*+,;=-._~")
        connection = PageConnection(parts.hostname, timeout=SOCKET_TIMEOUT, context=context)
        try:
            connection.request("GET", path, headers=HEADERS)
            with connection.getresponse() as response:
                if response.status in REDIRECTS:
                    target = response.headers.get("Location")
                    if not target or not target.isascii() or any(ord(c) < 32 for c in target):
                        raise research.ResearchError("The site returned an unusable redirect.")
                    url = urljoin(url, target).partition("#")[0]
                    # Some HTTPS sites still emit old absolute links for a moved
                    # page. Only try the HTTPS spelling on this exact host.
                    moved = urlsplit(url)
                    if moved.scheme == "http" and moved.netloc.lower() == parts.hostname:
                        url = moved._replace(scheme="https").geturl()
                    continue
                if response.status == 429:
                    raise research.ResearchError("The site reported a request limit. Wait before reading it again.")
                if response.status != 200:
                    raise research.ResearchError(f"The site returned HTTP {response.status}. No page text released.")
                return url, redirects, *read_body(response)
        finally:
            connection.close()
    raise research.ResearchError("Too many page redirects. Choose a direct public link.")


class PageText(HTMLParser):
    """Collect static text without loading or interpreting any linked resources."""

    SKIP = frozenset("script style noscript template iframe object svg canvas audio video nav "
                     "button select textarea datalist".split())
    VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
    HEAD = frozenset("head base link meta noscript script style template title".split())
    LISTS = frozenset(("ol", "ul", "menu"))
    BLOCK = frozenset("address article aside blockquote br caption dd details div dl dt fieldset "
                      "figcaption figure footer h1 h2 h3 h4 h5 h6 header hr li main ol p pre "
                      "section summary table tr ul".split())

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = []
        self.content = []
        self.line = []
        self.cells = None
        self.in_title = self.in_head = self.pre = False
        self.skip = None
        self.depth = self.nested_lists = 0

    def flush(self):
        if self.cells is not None:
            self.line.append(" ")
            return
        raw = "".join(self.line)
        self.line.clear()
        line = raw.strip("\n") if self.pre else " ".join(raw.split())
        if line:
            self.content.append(line)

    def end_cell(self):
        self.cells.append(" ".join("".join(self.line).split()))
        self.line.clear()

    def end_row(self):
        if self.cells is None:
            self.flush()
            return
        self.end_cell()
        if any(self.cells):
            self.content.append(" | ".join(self.cells).strip())
        self.cells = None

    def skip_ended(self, tag, closing=False):
        # Some HTML end tags are optional, including </li> and </p>.
        if self.skip == "li":
            if tag in self.LISTS:
                if closing and not self.nested_lists:
                    return True
                self.nested_lists += -1 if closing else 1
            if tag == "li" and not self.nested_lists:
                return True
        if self.skip == "p" and tag in self.BLOCK and tag != "br":
            return True
        if self.skip in ("td", "th") and tag in ("td", "th", "tr", "table"):
            return True
        if self.skip == "tr" and tag in ("tr", "table"):
            return True
        if tag == self.skip:
            self.depth += -1 if closing else 1
        return self.depth == 0

    def handle_starttag(self, tag, attrs):
        if self.skip:
            if not self.skip_ended(tag):
                return
            self.skip = None
        if self.in_head and tag not in self.HEAD:
            self.in_head = self.in_title = False
        attrs = dict(attrs)
        if tag in self.SKIP or "hidden" in attrs or (attrs.get("aria-hidden") or "").strip().lower() == "true":
            if tag not in self.VOID:
                self.skip, self.depth, self.nested_lists = tag, 1, 0
            return
        if tag == "head":
            self.in_head = True
        elif tag == "title":
            self.in_title = True
        elif tag == "body":
            self.in_head = self.in_title = False
        elif tag in ("table", "tr"):
            self.end_row()
        elif tag in ("td", "th"):
            if self.cells is None:
                self.flush()
                self.cells = []
            else:
                self.end_cell()
        elif self.pre:
            if tag == "br":
                self.line.append("\n")
        elif tag in self.BLOCK:
            self.flush()
            self.pre = tag == "pre"

    def handle_endtag(self, tag):
        if self.skip:
            if not self.skip_ended(tag, closing=True):
                return
            self.skip = None
        if tag == "title":
            self.in_title = False
        elif tag == "head":
            self.in_head = self.in_title = False
        elif tag in ("tr", "table"):
            self.end_row()
        elif tag in self.BLOCK and (not self.pre or tag == "pre"):
            self.flush()
            self.pre = False

    def handle_data(self, data):
        if self.skip:
            return
        if self.in_title:
            self.title.append(data)
        elif not self.in_head or data.strip():
            self.in_head = False
            self.line.append(data)

    def extracted(self):
        title = " ".join("".join(self.title).split())[:research.TITLE_CHARS]
        self.end_row()
        return title, "\n".join(self.content)


CHARSETS = {
    "utf-8": "utf-8-sig", "utf8": "utf-8-sig", "us-ascii": "ascii", "ascii": "ascii",
    "windows-1252": "cp1252", "cp1252": "cp1252", "iso-8859-1": "latin-1",
    "iso8859-1": "latin-1", "latin1": "latin-1",
    "utf-16": "utf-16", "utf-16le": "utf-16-le", "utf-16be": "utf-16-be",
}


def decode_body(body, media, charset):
    if body.startswith(b"\xef\xbb\xbf"):
        charset = "utf-8"
    elif body.startswith((b"\xff\xfe", b"\xfe\xff")):
        charset = "utf-16"
    elif not charset and media in ("text/html", "application/xhtml+xml"):
        meta = re.search(br"""<meta\b[^>]*?\bcharset\s*=\s*["']?\s*([\w.-]+)""", body[:1024], re.I)
        if meta:
            charset = meta[1].decode("ascii")
    codec = CHARSETS.get((charset or "utf-8").lower())
    if media == "text/html" and codec == "latin-1":
        codec = "cp1252"
    if not codec:
        raise research.ResearchError("The page uses an unsupported character encoding. Try another source.")
    try:
        text = body.decode(codec)
    except UnicodeError as exc:
        raise research.ResearchError("Could not decode the page text. Try another source.") from exc
    if "\x00" in text:
        raise research.ResearchError("This response does not appear to be a text page.")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def clean(text):
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "", text).strip("\n")


def extract(url, redirects, media, charset, body, offset):
    text = decode_body(body, media, charset)
    title = ""
    if not research.plain_document(media):
        parser = PageText()
        parser.feed(text)
        parser.close()
        title, text = parser.extracted()
    text = clean(text)
    if not text.strip():
        raise research.ResearchError("No readable static text found. The site may require JavaScript or sign-in.")
    if not 0 <= offset < len(text):
        raise research.ResearchError("The offset is outside this page. Start at 0 and use next_offset.")
    end = offset + research.PAGE_CHARS
    return {"source_url": url, "title": clean(title), "content_type": media,
            "text": text[offset:end], "offset": offset, "next_offset": end if end < len(text) else None,
            "total_characters": len(text), "text_sha256": sha256(text.encode("utf-8")).hexdigest(),
            "redirect_count": redirects, "body_bytes": len(body)}


def main():
    try:
        url = sys.stdin.buffer.read(4 * research.URL_CHARS + 1).decode("utf-8")
        research.validate_question(url, "page")
        offset = int(sys.argv[1])
        if sys.argv[2:] == ["--self-test"]:
            body = b"<main><h1>Offline page</h1><p>Snow &#38634; &amp; ice</p></main>"
            response = (url, 0, "text/html", None, body)
        elif len(sys.argv) == 2:
            response = fetch(url)
        else:
            raise research.ResearchError("Unexpected page reader options.")
        page = extract(*response, offset)
    except research.ResearchError as exc:
        message = str(exc)
    except ssl.SSLError:
        message = "Could not establish a trusted HTTPS connection to the page."
    except TimeoutError:
        message = "The site took too long to respond. Try again later."
    except (OSError, http.client.HTTPException):
        message = "Could not reach the page or finish reading it. Check the public link and connection."
    except (ValueError, TypeError, IndexError, RecursionError, AssertionError):
        message = "Unexpected page response. No page text released."
    else:
        print(json.dumps(page))
        return 0
    print(json.dumps({"error": message}), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
