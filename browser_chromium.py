# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one intercepted HTTPS document inside the offline Linux guest."""
import base64
from collections.abc import Callable
from contextlib import contextmanager
import json
import os
import re
import select
import signal
import struct
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit


DEADLINE_SECONDS = 60
MAX_IMAGE = 2 * 1024 * 1024
MAX_MESSAGE = 8 * 1024 * 1024
WIDTH, HEIGHT = 1280, 800
TIMED_OUT = "Chromium rendering timed out."
FAILED = "Chromium could not render this document."
KINDS = {name: name.lower() for name in ("Script", "Stylesheet", "Image", "Font", "Fetch", "XHR")}
CSP = (
    "default-src 'none'; sandbox allow-scripts allow-same-origin; base-uri 'self'; "
    "form-action 'none'; frame-ancestors 'none'; frame-src 'none'; child-src 'none'; "
    "worker-src 'none'; object-src 'none'; connect-src 'self'; img-src 'self' data:; "
    "font-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'"
)


def _origin(url):
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if (parts.scheme == "https" and host and host.isascii()
                and parts.netloc.lower() in (host, host + ":443")):
            return host
    except ValueError:
        pass
    return None


def _headers(media, charset):
    # Forward no site headers, cookies or redirects. Media and charset are
    # the only response metadata carried across the guest boundary.
    if not re.fullmatch(r"[a-z0-9.+_-]+/[a-z0-9.+_-]+", media):
        raise ValueError("Unsupported browser content type.")
    if charset and re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", charset):
        media += "; charset=" + charset
    return [{"name": "Content-Type", "value": media},
            {"name": "Cache-Control", "value": "no-store"},
            {"name": "X-Content-Type-Options", "value": "nosniff"},
            {"name": "Referrer-Policy", "value": "no-referrer"},
            {"name": "X-DNS-Prefetch-Control", "value": "off"},
            {"name": "Content-Security-Policy", "value": CSP}]


def _valid_snapshot(value):
    numbers = ("expanded", "scroll_y", "document_height", "viewport_height")
    if not isinstance(value, dict) or set(value) - {"controls"} != {"title", "text", "links", "limited", *numbers}:
        return False
    controls = value.get("controls", [])
    if (not isinstance(controls, list) or len(controls) > 32 or
            any(not isinstance(c, dict) or set(c) != {"label", "kind"} or
                not isinstance(c["label"], str) or not isinstance(c["kind"], str) for c in controls)):
        return False
    if (type(value["limited"]) is not bool or not isinstance(value["title"], str) or not isinstance(value["text"], str)
            or any(type(value[key]) is not int for key in numbers) or not isinstance(value["links"], list)):
        return False
    return all(isinstance(link, dict) and set(link) == {"label", "url"}
               and isinstance(link["label"], str) and isinstance(link["url"], str) for link in value["links"])


class _Pipe:
    """NUL-framed CDP. Drain both directions even during a large fulfillment."""

    def __init__(self, reader, writer, deadline):
        self.reader, self.writer = reader, writer
        self.deadline = deadline
        self.buffer = bytearray()
        os.set_blocking(writer, False)

    def _read(self):
        chunk = os.read(self.reader, 65536)
        if not chunk:
            raise ValueError("Chromium closed its control pipe.")
        self.buffer.extend(chunk)
        if len(self.buffer) > MAX_MESSAGE:
            raise ValueError("Chromium response exceeds the size limit.")

    def send(self, message):
        packet = memoryview(json.dumps(message, separators=(",", ":")).encode() + b"\0")
        while packet:
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise ValueError(TIMED_OUT)
            readable, writable, _ = select.select([self.reader], [self.writer], [], left)
            if readable:
                self._read()
            if writable:
                packet = packet[os.write(self.writer, packet):]

    def receive(self, until):
        start = 0
        while True:
            end = self.buffer.find(b"\0", start)
            if end != -1:
                packet = self.buffer[:end]
                del self.buffer[:end + 1]
                try:
                    value = json.loads(packet)
                except (ValueError, RecursionError):
                    raise ValueError("Invalid Chromium response.") from None
                if not isinstance(value, dict):
                    raise ValueError("Invalid Chromium response.")
                return value
            left = until - time.monotonic()
            if left <= 0 or not select.select([self.reader], [], [], left)[0]:
                return None
            start = len(self.buffer)
            self._read()


# Popen closes unrelated descriptors first. Map its pipes to Chromium's
# descriptors in a fresh interpreter, without a thread-unsafe preexec_fn.
_EXEC = """import os, sys
os.dup2(0, 3)
os.dup2(1, 4)
os.dup2(2, 0)
os.dup2(2, 1)
os.execv(sys.argv[1], sys.argv[1:])
"""


def _expired(signum, frame):
    raise TimeoutError


@contextmanager
def _launch(executable, deadline):
    if sys.platform != "linux" or os.geteuid() == 0 or not os.path.isabs(executable):
        raise ValueError("Chromium requires an unprivileged Linux guest and an absolute executable path.")
    with tempfile.TemporaryDirectory(prefix="chromium-") as home:
        args = [sys.executable, "-I", "-S", "-c", _EXEC, executable,
                "--remote-debugging-pipe", "--user-data-dir=" + home + "/profile",
                "--window-size=%d,%d" % (WIDTH, HEIGHT), "--disable-gpu",
                "--disable-dev-shm-usage", "--disable-background-networking", "--no-proxy-server",
                "--host-resolver-rules=MAP * ~NOTFOUND", "--disable-component-update",
                "--disable-extensions", "--disable-sync", "--no-first-run",
                "--deny-permission-prompts", "--disable-notifications", "--mute-audio"]
        env = {"HOME": home, "TMPDIR": home, "XDG_RUNTIME_DIR": home,
               "PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"}
        with subprocess.Popen(args, cwd=home, env=env, start_new_session=True, bufsize=0,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            try:
                # This one-shot guest runs on its main thread. Bound even a
                # synchronous get_asset call waiting on the guest's host pipe.
                previous = signal.signal(signal.SIGALRM, _expired)
                try:
                    signal.setitimer(signal.ITIMER_REAL, max(0.001, deadline - time.monotonic()))
                    yield _Pipe(proc.stdout.fileno(), proc.stdin.fileno(), deadline)
                finally:
                    signal.setitimer(signal.ITIMER_REAL, 0)
                    signal.signal(signal.SIGALRM, previous)
            finally:
                # Reap the whole session's process group, including on timeout.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


class _Page:
    def __init__(self, pipe, url, document, get_asset):
        self.pipe = pipe
        self.url = url
        self.origin = _origin(url)
        self.document = document
        self.get_asset = get_asset
        self.sequence = 0
        self.session = self.frame = self.loader = self.loaded = None
        self.document_command = None
        self.last_request = 0

    def _send(self, method, **params):
        self.sequence += 1
        message = {"id": self.sequence, "method": method, "params": params}
        if self.session:
            message["sessionId"] = self.session
        self.pipe.send(message)
        return self.sequence

    def _request(self, event):
        request, kind = event["request"], event["resourceType"]
        url = request["url"]
        resource = None
        if (event.get("frameId") == self.frame and request["method"] == "GET"
                and not request.get("hasPostData") and not request.get("postData")
                and _origin(url) == self.origin):
            # The fresh blank target has no page code until this first GET.
            # Chrome canonicalizes the URL, including Unicode and default ports.
            if kind == "Document" and self.document is not None:
                resource, self.document = self.document, None
            elif self.document is None and kind in KINDS and len(url) <= 2048:
                resource = self.get_asset(url, KINDS[kind])
        if resource is None:
            self._send("Fetch.failRequest", requestId=event["requestId"],
                       errorReason="Aborted" if kind == "Document" else "BlockedByClient")
        else:
            media, charset, body = resource
            command = self._send("Fetch.fulfillRequest", requestId=event["requestId"], responseCode=200,
                                 responseHeaders=_headers(media, charset),
                                 body=base64.b64encode(body).decode("ascii"))
            if kind == "Document":
                self.document_command = command
        self.last_request = time.monotonic()

    def _event(self, message):
        if self.document_command is not None and message.get("id") == self.document_command and "error" in message:
            raise ValueError(FAILED)
        if not self.session or message.get("sessionId") != self.session:
            return
        method, event = message.get("method"), message.get("params", {})
        if method == "Fetch.requestPaused":
            self._request(event)
        elif method == "Page.lifecycleEvent" and event.get("frameId") == self.frame and event["name"] == "load":
            self.loaded = event["loaderId"]
            self.last_request = time.monotonic()
        elif method == "Page.javascriptDialogOpening":
            self._send("Page.handleJavaScriptDialog", accept=False)
        elif method == "Page.frameNavigated" and self.loader:
            frame = event["frame"]
            if "parentId" not in frame and frame.get("loaderId") != self.loader:
                raise ValueError("The page tried to change documents.")
        elif method == "Inspector.targetCrashed":
            raise ValueError(FAILED)

    def call(self, method, **params):
        # A paused request can arrive *before* Page.navigate returns. Reply
        # without recursively waiting for the acknowledgments of Fetch commands.
        command = self._send(method, **params)
        while time.monotonic() < self.pipe.deadline:
            message = self.pipe.receive(self.pipe.deadline)
            if message is None:
                break
            if message.get("id") == command:
                if "error" in message:
                    raise ValueError("Chromium could not complete " + method + ".")
                return message["result"]
            self._event(message)
        raise ValueError(TIMED_OUT)

    def _settle(self, seconds, quiet):
        until = min(self.pipe.deadline, time.monotonic() + seconds)
        self.last_request = time.monotonic()
        while time.monotonic() < until:
            stop = until
            if self.loaded == self.loader:
                stop = min(stop, self.last_request + quiet)
            if time.monotonic() >= stop:
                break
            message = self.pipe.receive(stop)
            if message is None:
                break
            self._event(message)

    def open(self):
        target = self.call("Target.createTarget", url="about:blank")["targetId"]
        self.call("Browser.setDownloadBehavior", behavior="deny")
        # CDP denies every permission outside this empty allowlist.
        self.call("Browser.grantPermissions", permissions=[])
        self.session = self.call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
        self.call("Page.enable")
        self.call("Page.setLifecycleEventsEnabled", enabled=True)
        self.call("Network.setBypassServiceWorker", bypass=True)
        self.call("Network.setCacheDisabled", cacheDisabled=True)
        self.call("Emulation.setDeviceMetricsOverride", width=WIDTH, height=HEIGHT,
                  deviceScaleFactor=1, mobile=False)
        self.frame = self.call("Page.getFrameTree")["frameTree"]["frame"]["id"]
        self.call("Fetch.enable", patterns=[{"urlPattern": "*", "requestStage": "Request"}])
        nav = self.call("Page.navigate", url=self.url)
        self.loader = nav.get("loaderId")
        if (not self.loader or self.document is not None or nav.get("errorText")
                or nav.get("isDownload") or nav.get("frameId") != self.frame):
            raise ValueError(FAILED)
        self._settle(12, 0.65)
        frame = self.call("Page.getFrameTree")["frameTree"]["frame"]
        if (frame.get("loaderId") != self.loader or frame.get("unreachableUrl")
                or _origin(frame["url"]) != self.origin):
            raise ValueError(FAILED)

    def snapshot(self, script, expand, scroll, *, reveal=(), wait=0, focus=""):
        context = self.call("Page.createIsolatedWorld", frameId=self.frame,
                            worldName="reader")["executionContextId"]

        def read(**kwargs):
            options = json.dumps({"expand": False, "scroll": 0, "prepare": False, **kwargs})
            response = self.call("Runtime.evaluate", contextId=context, returnByValue=True,
                                 awaitPromise=True, userGesture=False, silent=True,
                                 expression="(" + script + "\n)(" + options + ")")
            result = response.get("result", {}).get("value")
            if "reveal" in kwargs or "focus" in kwargs:
                valid = (isinstance(result, dict) and set(result) == {"state"} and
                         result["state"] in ("applied", "missing", "already", "ambiguous"))
            elif kwargs.get("prepare"):
                valid = isinstance(result, dict) and type(result.get("expanded")) is int
            else:
                valid = _valid_snapshot(result)
            if "exceptionDetails" in response or not valid:
                raise ValueError("Could not read the rendered page.")
            return result

        def prepare_view(start):
            # Intermediate viewports let intersection observers load new
            # rows before a long scroll is clamped to the old document height.
            count = 0
            for step in range(start, scroll + 1):
                count += read(prepare=True, expand=expand, scroll=step,
                              preserveScroll=bool(reveal and not scroll))["expanded"]
                self._settle(3 if step == scroll else 1, 0.4 if step == scroll else 0.18)
            return count

        expanded = 0
        prepared = False
        # Always replay explicit choices on the fresh document, in order.
        # Never guess at another label or re-activate a completed step.
        for label in reveal:
            state = read(reveal=label)["state"]
            # The previous view may have uncovered a button only after a
            # scroll or passive expansion. Recreate that requested view once.
            if state == "missing" and not prepared and (scroll or expand):
                expanded += prepare_view(1 if scroll else 0)
                prepared = True
                state = read(reveal=label)["state"]
            if state == "missing" and wait:
                self._settle(wait, wait)
                wait = 0
                state = read(reveal=label)["state"]
            if state == "missing":
                raise ValueError("That reading control is unavailable. Check the current list of controls and try again.")
            if state == "ambiguous":
                raise ValueError("That name matches multiple reading controls. Choose a unique label.")
            if state == "applied":
                self._settle(4, 0.55)

        if scroll or expand:
            # Position the final view after the selected content has changed.
            # Do not walk the whole page again after a successful retry.
            expanded += prepare_view(scroll if prepared or not scroll else 1)
        if wait:
            self._settle(wait, wait)
        focused = False
        if focus:
            focused = read(focus=focus)["state"] == "applied"
            if focused:
                self._settle(2, 0.35)
        result = read(scroll=scroll, preserveScroll=focused or bool(reveal and not scroll))
        result["expanded"] = expanded
        if "controls" in result or reveal or focus:
            result.update(applied=list(reveal), focused=focused)
        return result

    def screenshot(self):
        options = {"format": "png", "fromSurface": True, "captureBeyondViewport": False}
        for scale in (1, 0.625):
            if scale != 1:
                # Keep the same CSS viewport and scroll offset on photo-heavy pages.
                viewport = self.call("Page.getLayoutMetrics")["cssVisualViewport"]
                options["clip"] = {"x": viewport["pageX"], "y": viewport["pageY"],
                                   "width": WIDTH, "height": HEIGHT, "scale": scale}
            data = self.call("Page.captureScreenshot", **options)["data"]
            if len(data) > 4 * ((MAX_IMAGE + 2) // 3):
                continue
            try:
                image = base64.b64decode(data, validate=True)
            except ValueError:
                raise ValueError("Invalid Chromium screenshot.") from None
            if len(image) > MAX_IMAGE:
                continue
            if (len(image) < 45 or not image.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR")
                    or not image.endswith(b"\0\0\0\0IEND\xaeB\x60\x82")
                    or struct.unpack_from(">II", image, 16) != (int(WIDTH * scale), int(HEIGHT * scale))):
                raise ValueError("Invalid Chromium screenshot.")
            return data
        raise ValueError("The screenshot exceeds the 2 MiB limit.")


def render_html(*, executable: str, url: str, media: str, charset: str | None, body: bytes,
                dom_script: str, get_asset: Callable[[str, str], tuple[str, str | None, bytes] | None],
                expand: bool, scroll: int, screenshot: bool, reveal=(), wait: int = 0, focus: str = "") -> dict:
    """Use one fresh, sandboxed shell and the guest's trusted DOM reader."""
    if not _origin(url):
        raise ValueError("The browser needs an HTTPS document.")
    if (type(expand) is not bool or type(screenshot) is not bool
            or type(scroll) is not int or not 0 <= scroll <= 12
            or not isinstance(reveal, (tuple, list)) or len(reveal) > 4
            or not all(isinstance(v, str) and 1 <= len(v) <= 120 and v == v.strip() for v in reveal)
            or type(wait) is not int or not 0 <= wait <= 20
            or not isinstance(focus, str) or len(focus) > 160 or (focus and scroll)):
        raise ValueError("Invalid browser view options.")
    deadline = time.monotonic() + DEADLINE_SECONDS
    try:
        with _launch(executable, deadline) as pipe:
            page = _Page(pipe, url, (media, charset, body), get_asset)
            page.open()
            result = page.snapshot(dom_script, expand, scroll, reveal=reveal, wait=wait, focus=focus)
            result["image"] = page.screenshot() if screenshot else None
            return result
    except TimeoutError:
        raise ValueError(TIMED_OUT) from None
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Could not start or communicate with Chromium.") from None
    except (KeyError, TypeError, AttributeError):
        raise ValueError("Invalid Chromium response.") from None
