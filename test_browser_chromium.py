# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline CDP fixtures. No Chromium installation, profile or network needed."""
import base64
from collections import deque
from contextlib import nullcontext
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, patch
import zlib

import browser_chromium as browser


URL = "https://example.org/article"
BODY = b"<title>Example</title><script src='/app.js'></script>"


def png(width, height):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    data = zlib.compress(bytes((width + 1) * height))
    raw = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", data) + chunk(b"IEND", b"")
    return base64.b64encode(raw).decode("ascii")


def paused(name, kind, *, url=URL, method="GET", frame="main"):
    return {"sessionId": "reader", "method": "Fetch.requestPaused", "params": {
        "requestId": name, "frameId": frame, "resourceType": kind,
        "request": {"method": method, "url": url},
    }}


class Protocol:
    """Defer the navigation reply until the client serves its paused request."""

    def __init__(self):
        self.deadline = time.monotonic() + 30
        self.sent = []
        self.events = deque()
        self.assets = []
        self.images = deque()
        self.nav = None
        self.failed = None
        self.evaluations = 0
        self.states = deque()

    def params(self, method):
        return [m["params"] for m in self.sent if m["method"] == method]

    def send(self, message):
        self.sent.append(message)
        method, params = message["method"], message["params"]
        result = {}
        reply = {"id": message["id"], "result": result}
        if method == self.failed:
            reply = {"id": message["id"], "error": {"message": "raw diagnostic"}}
        elif method == "Target.createTarget":
            result["targetId"] = "target"
        elif method == "Target.attachToTarget":
            result["sessionId"] = "reader"
        elif method == "Page.getFrameTree":
            result["frameTree"] = {"frame": {"id": "main", "loaderId": "load", "url": URL}}
        elif method == "Page.navigate":
            result.update(frameId="main", loaderId="load")
            self.nav = reply
            self.events.append(paused("doc", "Document"))
            return
        elif method == "Fetch.fulfillRequest" and params["requestId"] == "doc":
            self.events.extend([reply, self.nav, *self.assets])
            self.events.append({"sessionId": "reader", "method": "Page.lifecycleEvent",
                                "params": {"frameId": "main", "name": "load", "loaderId": "load"}})
            return
        elif method == "Page.createIsolatedWorld":
            result["executionContextId"] = 19
        elif method == "Runtime.evaluate":
            self.evaluations += 1
            options = json.loads(params["expression"].rsplit(")(", 1)[1][:-1])
            result["result"] = {"value": {
                "title": "News", "text": "Updated" if self.evaluations > 1 else "Story", "limited": False,
                "links": [{"label": "More", "url": URL + "/more"}], "expanded": 2 if options["expand"] else 0,
                "scroll_y": 800 * options["scroll"], "document_height": 3600, "viewport_height": 800,
            }}
            if options["prepare"]:
                result["result"]["value"] = {"expanded": 2 if options["expand"] else 0}
            if "reveal" in options or "focus" in options:
                result["result"]["value"] = {"state": self.states.popleft()}
            elif self.states and not options["prepare"]:
                raise AssertionError("The browser skipped a reading step.")
            if self.evaluations == 1 and options["scroll"]:
                self.events.extend([reply, paused("lazy", "Image", url=URL + "/photo")])
                return
        elif method == "Page.getLayoutMetrics":
            result["cssVisualViewport"] = {"pageX": 0, "pageY": 800}
        elif method == "Page.captureScreenshot":
            result["data"] = self.images.popleft()
        self.events.append(reply)

    def receive(self, until):
        return self.events.popleft() if self.events else None


class RenderingTests(unittest.TestCase):
    def setUp(self):
        self.cdp = Protocol()
        self.asset = Mock(return_value=None)

    def render(self, **kwargs):
        options = dict(executable="/guest/shell", url=URL, media="text/html", charset="utf-8", body=BODY,
                       dom_script="options => options", get_asset=self.asset, expand=False, scroll=0,
                       screenshot=False)
        options.update(kwargs)
        with patch.object(browser, "_launch", return_value=nullcontext(self.cdp)):
            return browser.render_html(**options)

    def test_named_choices_replay_in_order_and_scroll_is_preserved_for_focus(self):
        self.cdp.states.extend(["already", "applied", "applied"])
        names = ['Part "A"', "Show more"]
        result = self.render(reveal=names, focus="A line with ' and \u96ea")
        calls = self.cdp.params("Runtime.evaluate")
        params = [json.loads(p["expression"].rsplit(")(", 1)[1][:-1]) for p in calls]
        self.assertEqual([p.get("reveal") for p in params[:2]], names)
        self.assertEqual(params[2]["focus"], "A line with ' and \u96ea")
        self.assertTrue(params[3]["preserveScroll"])
        self.assertTrue(result["focused"])
        self.assertEqual(result["applied"], names)
        self.assertTrue(all(p["contextId"] == 19 and p["userGesture"] is False for p in calls))

    def test_missing_or_ambiguous_choice_stops_before_later_steps(self):
        for state, diagnostic in [("missing", "unavailable"), ("ambiguous", "multiple")]:
            self.cdp = Protocol()
            self.cdp.states.append(state)
            with self.subTest(state=state), self.assertRaisesRegex(ValueError, diagnostic):
                self.render(reveal=["Unclear", "Next page"], screenshot=True)
            self.assertEqual(self.cdp.evaluations, 1)
            self.assertEqual(self.cdp.params("Page.captureScreenshot"), [])

    def test_late_appearance_retries_only_the_missing_step_with_a_shared_wait(self):
        self.cdp.states.extend(["applied", "missing", "applied", "missing"])
        with patch.object(browser._Page, "_settle") as settle:
            result = self.render(reveal=["More", "Next"], wait=3, focus="Absent")
        self.assertEqual(result["applied"], ["More", "Next"])
        self.assertFalse(result["focused"])
        self.assertEqual([c.args for c in settle.call_args_list].count((3, 3)), 1)

    def test_long_scroll_gives_lazy_pages_each_intermediate_position(self):
        with patch.object(browser._Page, "_settle") as settle:
            self.render(scroll=4, wait=2)
        steps = [json.loads(p["expression"].rsplit(")(", 1)[1][:-1])["scroll"]
                 for p in self.cdp.params("Runtime.evaluate")]
        self.assertEqual(steps, [1, 2, 3, 4, 4])
        settle.assert_called_with(2, 2)

    def test_extended_wait_is_opt_in_and_respects_the_maximum(self):
        with patch.object(browser._Page, "_settle") as settle:
            self.render(wait=20)
            settle.assert_called_with(20, 20)
        with self.assertRaisesRegex(ValueError, "Invalid browser view options"):
            self.render(wait=21)

    def test_missing_step_recreates_requested_view_without_repeating_prior_clicks(self):
        self.cdp.states.extend(["applied", "missing", "applied"])
        result = self.render(reveal=["Details", "Load more"], scroll=3)
        calls = [json.loads(p["expression"].rsplit(")(", 1)[1][:-1])
                 for p in self.cdp.params("Runtime.evaluate")]
        self.assertEqual([p.get("reveal", p["scroll"]) for p in calls],
                         ["Details", "Load more", 1, 2, 3, "Load more", 3, 3])
        self.assertEqual(result["applied"], ["Details", "Load more"])

    def test_original_document_and_isolated_snapshot(self):
        result = self.render()
        self.assertEqual(result, {"title": "News", "text": "Story", "limited": False, "expanded": 0, "scroll_y": 0,
                                  "document_height": 3600, "viewport_height": 800, "image": None,
                                  "links": [{"label": "More", "url": URL + "/more"}]})
        self.asset.assert_not_called()
        self.assertEqual(self.cdp.params("Page.navigate"), [{"url": URL}])
        self.assertEqual(self.cdp.params("Browser.setDownloadBehavior"), [{"behavior": "deny"}])
        self.assertEqual(self.cdp.params("Browser.grantPermissions"), [{"permissions": []}])
        self.assertEqual(self.cdp.params("Network.setBypassServiceWorker"), [{"bypass": True}])
        self.assertEqual(self.cdp.params("Page.captureScreenshot"), [])
        doc, = self.cdp.params("Fetch.fulfillRequest")
        self.assertEqual(base64.b64decode(doc["body"]), BODY)
        headers = {h["name"]: h["value"] for h in doc["responseHeaders"]}
        self.assertEqual(headers["Content-Type"], "text/html; charset=utf-8")
        for rule in ("form-action 'none'", "worker-src 'none'", "frame-src 'none'", "object-src 'none'",
                     "script-src 'self' 'unsafe-inline'", "sandbox allow-scripts allow-same-origin"):
            self.assertIn(rule, headers["Content-Security-Policy"].split("; "))
        evaluation, = self.cdp.params("Runtime.evaluate")
        self.assertEqual(evaluation["contextId"], 19)
        self.assertFalse(evaluation["userGesture"])

    def test_only_supported_get_requests_reach_the_asset_callback(self):
        media = {"Script": "text/javascript", "Stylesheet": "text/css", "Image": "image/png",
                 "Font": "font/woff2", "Fetch": "application/json", "XHR": "text/plain"}
        self.cdp.assets = [paused(k, k, url=URL + "/" + k) for k in media]
        self.cdp.assets.extend([
            paused("missing", "Image"), paused("other", "Image", url="https://example.com/pic"),
            paused("post", "Fetch", method="POST"), paused("move", "Document", url=URL + "/next"),
            paused("nested", "Document", frame="sub"), paused("audio", "Media"),
        ])
        self.asset.side_effect = [*((m, None, b"content") for m in media.values()), None]
        self.render()
        self.assertEqual([call.args for call in self.asset.call_args_list],
                         [(URL + "/" + k, k.lower()) for k in media] + [(URL, "image")])
        self.assertEqual([r["requestId"] for r in self.cdp.params("Fetch.fulfillRequest")], ["doc", *media])
        self.assertEqual([r["requestId"] for r in self.cdp.params("Fetch.failRequest")],
                         ["missing", "other", "post", "move", "nested", "audio"])
        self.assertEqual(self.cdp.params("Fetch.continueRequest"), [])

    def test_settles_after_disclosure_and_scroll_then_captures_viewport(self):
        image = png(1280, 800)
        self.cdp.images.append(image)
        result = self.render(expand=True, scroll=1, screenshot=True)
        self.asset.assert_called_once_with(URL + "/photo", "image")
        self.assertEqual(self.cdp.evaluations, 2)
        options = [json.loads(p["expression"].rsplit(")(", 1)[1][:-1])
                   for p in self.cdp.params("Runtime.evaluate")]
        self.assertEqual([o["prepare"] for o in options], [True, False])
        self.assertEqual((result["text"], result["expanded"], result["scroll_y"]), ("Updated", 2, 800))
        self.assertEqual(result["image"], image)
        capture, = self.cdp.params("Page.captureScreenshot")
        self.assertFalse(capture["captureBeyondViewport"])

    def test_large_screenshot_retries_the_same_viewport_at_smaller_scale(self):
        small = png(800, 500)
        self.cdp.images.extend(["A" * 2800000, small])
        self.assertEqual(self.render(scroll=1, screenshot=True)["image"], small)
        self.assertEqual(self.cdp.params("Page.captureScreenshot")[1]["clip"],
                         {"x": 0, "y": 800, "width": 1280, "height": 800, "scale": 0.625})

    def test_unusable_screenshots(self):
        for images, error in ((["A" * 2800000] * 2, "2 MiB"), (["?"], "Invalid"), ([png(10, 20)], "Invalid")):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                self.cdp = Protocol()
                self.cdp.images.extend(images)
                self.render(screenshot=True)

    def test_deadline_and_diagnostics(self):
        self.cdp.failed = "Fetch.enable"
        with self.assertRaisesRegex(ValueError, "Fetch.enable") as caught:
            self.render()
        self.assertNotIn("raw diagnostic", str(caught.exception))
        self.assertEqual(self.cdp.params("Page.navigate"), [])
        self.cdp.deadline = 0
        with self.assertRaisesRegex(ValueError, "timed out"):
            self.render()

    def test_document_fulfillment_error_does_not_wait_for_navigation(self):
        self.cdp.failed = "Fetch.fulfillRequest"
        with self.assertRaisesRegex(ValueError, "could not render"):
            self.render()
        self.assertEqual(self.cdp.params("Runtime.evaluate"), [])

    def test_a_different_committed_document_ends_the_snapshot(self):
        self.cdp.assets = [{"method": "Page.frameNavigated", "sessionId": "reader",
                            "params": {"frame": {"id": "main", "loaderId": "other"}}}]
        with self.assertRaisesRegex(ValueError, "change documents"):
            self.render()
        self.assertEqual(self.cdp.params("Runtime.evaluate"), [])

    def test_asset_callback_timeout_is_reported_without_host_details(self):
        self.cdp.assets = [paused("slow", "Script")]
        self.asset.side_effect = TimeoutError("host details")
        with self.assertRaisesRegex(ValueError, "timed out") as caught:
            self.render()
        self.assertNotIn("host details", str(caught.exception))

    def test_invalid_view_options(self):
        for option in ({"url": "http://example.org/"}, {"scroll": True}, {"scroll": -1}, {"scroll": 13},
                       {"expand": 1}, {"screenshot": "yes"}):
            with self.subTest(option=option), self.assertRaises(ValueError):
                self.render(**option)
        self.assertEqual(self.cdp.sent, [])


class TransportTests(unittest.TestCase):
    def test_fragmented_and_coalesced_packets_during_partial_writes(self):
        deadline = time.monotonic() + 5
        writes = bytearray()

        def write(fd, data):
            writes.extend(data[:5])
            return min(5, len(data))

        with (patch.object(os, "set_blocking", create=True), patch.object(os, "write", side_effect=write),
              patch.object(os, "read", side_effect=[b'{"id":', b'1}\0{"id":2}\0']),
              patch.object(browser.select, "select", side_effect=[([1], [2], []), ([], [2], []),
                                                                  ([1], [], []), ([], [], [])])):
            pipe = browser._Pipe(1, 2, deadline)
            pipe.send({"id": 3})
            self.assertEqual(writes, b'{"id":3}\0')
            self.assertEqual(pipe.receive(deadline), {"id": 1})
            self.assertEqual(pipe.receive(deadline), {"id": 2})
            self.assertIsNone(pipe.receive(deadline))

    def test_closed_pipe_and_malformed_or_oversized_packets(self):
        deadline = time.monotonic() + 5
        for chunk, error in ((b"", "closed"), (b"!\0", "Invalid"), (b"[]\0", "Invalid"), (b"x" * 17, "size")):
            with (self.subTest(error=error), patch.object(browser, "MAX_MESSAGE", 16),
                  patch.object(os, "set_blocking", create=True), patch.object(os, "read", return_value=chunk),
                  patch.object(browser.select, "select", return_value=([1], [], [])),
                  self.assertRaisesRegex(ValueError, error)):
                browser._Pipe(1, 2, deadline).receive(deadline)

    def test_fresh_profile_and_cleanup_on_exception(self):
        executable = str(Path(sys.executable).absolute())
        with (patch.object(sys, "platform", "linux"), patch.object(os, "geteuid", return_value=1000, create=True),
              patch.object(subprocess, "Popen") as launch, patch.object(browser, "_Pipe"),
              patch.object(os, "killpg", create=True) as kill, patch.object(browser, "signal") as signals):
            with self.assertRaisesRegex(ValueError, "stop"):
                with browser._launch(executable, time.monotonic() + 5):
                    args, = launch.call_args.args
                    kwargs = launch.call_args.kwargs
                    profile = Path(kwargs["cwd"])
                    self.assertTrue(profile.is_dir())
                    self.assertEqual(kwargs["env"]["HOME"], str(profile))
                    self.assertTrue(kwargs["start_new_session"])
                    self.assertIn("--remote-debugging-pipe", args)
                    self.assertNotIn("--no-sandbox", args)
                    self.assertFalse(any(a.startswith("--remote-debugging-port") for a in args))
                    raise ValueError("stop")
            self.assertFalse(profile.exists())
            kill.assert_called_once_with(launch.return_value.__enter__.return_value.pid, signals.SIGKILL)
            self.assertEqual(signals.setitimer.call_count, 2)
            signals.setitimer.assert_called_with(signals.ITIMER_REAL, 0)

    @unittest.skipUnless(os.name == "posix", "Linux guest pipe descriptors")
    def test_child_pipe_mapping_with_a_python_echo_worker(self):
        worker = "import os; data = os.read(3, 4096); os.write(4, data)"
        args = [sys.executable, "-I", "-S", "-c", browser._EXEC, sys.executable, "-I", "-S", "-c", worker]
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as proc:
            data, _ = proc.communicate(b'{"id":17}\0', timeout=5)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(data, b'{"id":17}\0')


if __name__ == "__main__":
    unittest.main()
