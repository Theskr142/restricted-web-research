# SPDX-License-Identifier: GPL-2.0-or-later
"""Synthetic desktop viewer tests. The optional Tk smoke test uses a withdrawn window."""
from contextlib import redirect_stderr
import io
import json
import subprocess
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

import browser_app as app
from test_browser_cli import response


URL = "https://example.org/story"
SEARCH = {"results": [], "limitations": ["Example only."], "receipt": app.research.search_receipt(0)}


def snapshot(text):
    data = response(text, url=URL, image=True)
    data["page"].update(text=text, next_offset=None)
    return data


def interactive(request, *, choices=(), text="Product dimensions\nHeight 42 in", focused=False):
    data = snapshot(text)
    data["page"].update(controls=[{"kind": kind, "label": label} for kind, label in choices],
                        applied=list(request.reveal), focused=focused)
    return data


class RequestTests(unittest.TestCase):
    def test_missing_cli_or_tk_has_an_actionable_message(self):
        for module, expected in (("research", "research.py"), ("tk", "Tk support")):
            with patch.object(app, module, None), redirect_stderr(io.StringIO()) as output:
                self.assertEqual(app.main(), 1)
                self.assertIn(expected, output.getvalue())

    def test_search_or_open(self):
        base = [sys.executable, "-I", str(app.CLI)]
        self.assertTrue(app.CLI.is_absolute())
        self.assertEqual(app.Request.parse(" public news ").command(), [*base, "--provider", "mwmbl"])
        self.assertEqual(app.Request.parse(" HTTPS://example.org/news ").command(),
                         [*base, "--browse", "--screenshot", "--all-text"])
        for text in ("  ", "http://example.org/", "https:/example.org/"):
            with self.assertRaises(ValueError):
                app.Request.parse(text)

    def test_viewport_limits_and_expansion(self):
        page = {"content_type": "text/html", "scroll_y": 0, "viewport_height": 800, "document_height": 1500}
        request = app.Request(URL, expand=True)
        self.assertIsNone(request.turn(page, -1))
        next_view = request.turn(page, 1)
        self.assertEqual(next_view.command()[3:],
                         ["--browse", "--screenshot", "--all-text", "--expand", "--scroll", "1"])
        page["scroll_y"] = 700
        self.assertIsNone(next_view.turn(page, 1))
        self.assertEqual(next_view.turn(page, -1), app.Request(URL, expand=True))
        page["document_height"] = 50_000
        self.assertIsNone(app.Request(URL, scroll=12).turn(page, 1))
        page["content_type"] = "text/plain"
        self.assertEqual(app.Request(URL).turn(page, 1).scroll, 1)

    def test_pdf_page_with_complete_text(self):
        page = {"content_type": "application/pdf", "page_number": 1, "page_count": 2}
        request = app.Request(URL, pdf_page=1)
        self.assertEqual(request.command()[3:], ["--browse", "--screenshot", "--all-text", "--pdf-page", "1"])
        self.assertIsNone(request.turn(page, -1))
        second = request.turn(page, 1)
        self.assertEqual(second, app.Request(URL, pdf_page=2))
        page["page_number"] = 2
        self.assertIsNone(second.turn(page, 1))
        self.assertEqual(second.turn(page, -1).pdf_page, 1)
        self.assertIsNone(app.Request(URL).turn({"content_type": "image/jpeg"}, 1))

    def test_interactive_command_round_trip_with_literal_labels(self):
        labels = ('--pdf-page=3', 'A & B "雪"', "Show more", "Show more")
        request = app.Request(URL, reveal=labels, wait=20, focus="--expand")
        command = request.command()
        self.assertEqual([arg for arg in command if arg.startswith("--reveal=")],
                         ["--reveal=" + label for label in labels])
        self.assertIn("--focus=--expand", command)
        self.assertNotIn(URL, command)
        with patch.object(sys, "argv", command[2:]):
            args = app.research.parse_args()
        self.assertEqual(args.browser_options, request.browser_options())
        self.assertEqual(args.browser_options["reveal"], list(labels))
        self.assertEqual(args.browser_options["wait"], 20)
        self.assertEqual(args.browser_options["focus"], "--expand")

    def test_centering_and_viewport_navigation_keep_reading_steps(self):
        request = app.Request(URL, scroll=4, expand=True, reveal=("Details",), wait=2)
        phrase = request.show_phrase("  [Height] 🌍  ")
        self.assertEqual(phrase.focus, "[Height] 🌍")
        self.assertEqual(phrase.scroll, 0)
        self.assertNotIn("--scroll", phrase.command())
        page = {"scroll_y": 1100, "viewport_height": 800, "document_height": 6000}
        for step, position in ((-1, 1), (1, 2)):
            expected = app.Request(URL, scroll=position, expand=True, reveal=("Details",), wait=2)
            self.assertEqual(phrase.turn(page, step), expected)
        page["scroll_y"] = 1600
        self.assertEqual(phrase.turn(page, -1).scroll, 1)
        self.assertEqual(phrase.turn(page, 1).scroll, 3)
        for invalid in (" ", "a\nb", "a\u202eb", "x" * 161):
            with self.assertRaises(ValueError):
                request.show_phrase(invalid)

    def test_opened_section_tracks_actual_scroll_instead_of_jumping_to_the_top(self):
        page = {"scroll_y": 3400, "viewport_height": 800, "document_height": 6000}
        request = app.Request(URL, reveal=("Dimensions",))
        self.assertEqual(request.turn(page, 1), app.Request(URL, scroll=5, reveal=request.reveal))
        self.assertEqual(request.turn(page, -1), app.Request(URL, scroll=4, reveal=request.reveal))
        page["scroll_y"] = 700
        self.assertIsNone(request.turn(page, -1))

    def test_pdf_and_search_do_not_pass_html_actions(self):
        settings = dict(expand=True, reveal=("Details",), focus="Height", wait=2)
        pdf = app.Request(URL, pdf_page=1, **settings)
        self.assertEqual(pdf.command(), app.Request(URL, pdf_page=1).command())
        self.assertEqual(pdf.browser_options(), app.Request(URL, pdf_page=1).browser_options())
        self.assertEqual(pdf.turn({"page_number": 1, "page_count": 3}, 1), app.Request(URL, pdf_page=2))
        self.assertEqual(app.Request("news", **settings).command(), app.Request("news").command())

    def test_reset_history_stays_with_the_current_run_of_views(self):
        history = app.History()
        history.push(app.Request(URL), snapshot("Earlier"))
        history.push(app.Request("search"), SEARCH)
        history.push(app.Request(URL, scroll=2), snapshot("Separate view"))
        self.assertIsNone(history.original())
        history.push(app.Request(URL), snapshot("Latest"))
        history.push(app.Request(URL, wait=3), snapshot("Extra time"))
        history.push(app.Request(URL, reveal=("Next",)), snapshot("Next"))
        self.assertEqual(history.original(), -2)
        for _ in range(app.HISTORY_LIMIT):
            history.push(app.Request(URL, expand=True), snapshot("Updated view"))
        self.assertIsNone(history.original())

    def test_bounded_history_drops_old_and_replaced_forward_visits(self):
        history = app.History()
        self.assertIsNone(history.current)
        for n in range(app.HISTORY_LIMIT + 2):
            history.push(app.Request(str(n)), {"results": []})
        self.assertEqual(len(history.visits), app.HISTORY_LIMIT)
        self.assertEqual(history.visits[0].request.value, "2")
        history.position -= 1
        self.assertTrue(history.can_move(1))
        history.push(app.Request("new search"), {"results": []})
        self.assertFalse(history.can_move(1))
        self.assertEqual(history.current.request.value, "new search")

    def test_text_position_is_per_visit_and_refresh_starts_over(self):
        history = app.History()
        history.push(app.Request(URL), snapshot("First page\n" * 3000))
        history.current.pages.turn(1)
        history.push(app.Request(URL), snapshot("Updated page\n" * 3000))
        self.assertEqual(history.current.pages.index, 0)
        history.position -= 1
        self.assertEqual(history.current.pages.index, 1)
        self.assertTrue(history.current.pages.part.startswith("First page"))

    def test_adjacent_pdf_navigation_uses_history_until_a_new_view_is_needed(self):
        viewer = app.BrowserApp.__new__(app.BrowserApp)
        viewer.job = None
        viewer.dirty = False
        viewer.history = app.History()
        viewer.message = MagicMock()
        viewer.start = MagicMock()
        viewer.render = MagicMock()
        viewer.history.push(app.Request(URL), response(url=URL, pdf=1))
        viewer.history.push(app.Request(URL, pdf_page=2), response(url=URL, pdf=2))
        viewer.navigate(app.Request(URL, pdf_page=1))
        self.assertEqual(viewer.history.position, 0)
        viewer.navigate(app.Request(URL, pdf_page=2))
        self.assertEqual(viewer.history.position, 1)
        self.assertEqual(viewer.render.call_count, 2)
        viewer.start.assert_not_called()
        viewer.navigate(app.Request(URL, pdf_page=3))
        viewer.start.assert_called_once_with(app.Request(URL, pdf_page=3))


class TextTests(unittest.TestCase):
    def test_round_trip_all_text_without_new_requests_or_missing_characters(self):
        with patch.object(subprocess, "Popen") as worker:
            for text in ("", "\n", "a" * 4096 + "\n\n", "雪\t🌍\n" * 128000, "x" * 512000):
                pages = app.TextPages(text)
                pages.turn(-1)
                self.assertEqual(pages.index, 0)
                parts = []
                for _ in pages.starts:
                    parts.append(pages.part)
                    self.assertLessEqual(len(pages.part), 16000)
                    self.assertLessEqual(max(map(len, pages.part.splitlines()), default=0), 4096)
                    pages.turn(1)
                self.assertEqual("".join(parts), text)
                self.assertEqual(pages.index, len(parts) - 1)
                for part in reversed(parts):
                    self.assertEqual(pages.part, part)
                    pages.turn(-1)
            worker.assert_not_called()

    def test_find_wraps_and_matches_literal_text_across_local_sections(self):
        marker = "[Rates+] 🌍"
        pages = app.TextPages("x" * 4093 + marker + "y" * 17000 + marker)
        pages.find(marker.lower())
        self.assertEqual(pages.match.start(), 4093)
        self.assertIn(marker, pages.part)
        pages.find(marker.lower())
        self.assertGreater(pages.index, 0)
        self.assertIn(marker, pages.part)
        pages.find(marker.lower())
        self.assertEqual(pages.index, 0)
        pages.find("missing")
        self.assertIsNone(pages.match)
        pages.find("")
        self.assertIsNone(pages.match)


class CliJobTests(unittest.TestCase):
    def setUp(self):
        launcher = patch.object(subprocess, "Popen")
        self.launch = launcher.start()
        self.addCleanup(launcher.stop)
        self.process = self.launch.return_value
        self.process.__enter__.return_value = self.process
        self.process.returncode = 0

    def test_queries_and_urls_go_only_to_utf8_stdin(self):
        for value, data in (("雪 & 🌍", SEARCH), (URL, snapshot("Snow 雪 🌍\n" * 8000))):
            job = app.CliJob(app.Request(value))
            self.process.communicate.return_value = (json.dumps(data).encode("utf-8"), b"")
            job.run()
            command = self.launch.call_args.args[0]
            options = self.launch.call_args.kwargs
            self.assertEqual(command, job.request.command())
            self.assertNotIn(value, command)
            self.assertFalse(options["shell"])
            for pipe in ("stdin", "stdout", "stderr"):
                self.assertEqual(options[pipe], subprocess.PIPE)
            self.process.communicate.assert_called_with(value.encode("utf-8"))
            self.assertEqual(job.result, data)
            self.assertIsNone(job.error)

    def test_incomplete_text_and_mismatched_results_do_not_reach_tk(self):
        for value, data in ((URL, response("x" * 17000, url=URL, image=True)), (URL, {"page": {}}),
                            ("news", dict(SEARCH, receipt=app.research.search_receipt(2)))):
            job = app.CliJob(app.Request(value))
            self.process.communicate.return_value = (json.dumps(data).encode("utf-8"), b"")
            job.run()
            self.assertIsNone(job.result)
            self.assertIn("Unexpected", job.error)

    def test_only_matching_applied_steps_reach_the_viewer(self):
        request = app.Request(URL, reveal=("Sizes", "Dimensions"), wait=2, focus="Height")
        for applied in ([], ["Sizes"], ["Dimensions", "Sizes"], ["Sizes", "Dimensions"]):
            with self.subTest(applied=applied):
                data = interactive(request, choices=[("menu", "Manuals")], focused=True)
                data["page"]["applied"] = applied
                job = app.CliJob(request)
                self.process.communicate.return_value = (json.dumps(data).encode(), b"")
                job.run()
                if applied == list(request.reveal):
                    self.assertEqual(job.result, data)
                else:
                    self.assertIsNone(job.result)
                    self.assertIn("Unexpected", job.error)

    def test_error_and_unexpected_response_do_not_become_visits(self):
        for status, out, err, expected in ((1, b"", b'{"error":"Request timed out."}', "timed out"),
                                           (1, b"", b'{"error":"Run python setup_browser.py first."}', "setup_browser"),
                                           (1, b"", b'{"error":"\\ud800"}', "Unexpected"),
                                           (2, b"", b"usage", "CLI version"),
                                           (0, b"{}", b"", "Unexpected"),
                                           (0, b"unexpected", b"", "Unexpected")):
            job = app.CliJob(app.Request(URL))
            self.process.returncode = status
            self.process.communicate.return_value = (out, err)
            job.run()
            self.assertIsNone(job.result)
            self.assertIn(expected, job.error)

    def test_stop_before_start_and_during_launch(self):
        job = app.CliJob(app.Request(URL))
        job.cancel()
        job.run()
        self.launch.assert_not_called()
        job = app.CliJob(app.Request(URL))
        self.process.__enter__.side_effect = lambda: job.cancel() or self.process
        self.process.communicate.return_value = (b"", b"")
        job.run()
        self.process.kill.assert_called_once_with()
        self.assertIsNone(job.result)

    def test_stop_discards_a_late_success(self):
        running, finished = threading.Event(), threading.Event()

        def communicate(_):
            running.set()
            finished.wait(3)
            return b'{"results":[]}', b""

        job = app.CliJob(app.Request("news"))
        self.process.communicate.side_effect = communicate
        self.process.kill.side_effect = finished.set
        job.start()
        self.assertTrue(running.wait(2))
        job.cancel()
        job.join(2)
        self.assertFalse(job.is_alive())
        self.assertTrue(finished.is_set())
        self.assertIsNone(job.result)

    def test_busy_window_ignores_a_second_request(self):
        viewer = app.BrowserApp.__new__(app.BrowserApp)
        viewer.job = app.CliJob(app.Request(URL))
        viewer.start(app.Request("news"))
        self.assertEqual(viewer.job.request.value, URL)
        self.launch.assert_not_called()


@unittest.skipIf(app.tk is None, "Tk is optional")
class ViewerTests(unittest.TestCase):
    def viewer(self):
        try:
            root = app.tk.Tk()
        except app.tk.TclError as exc:
            self.skipTest(f"Tk desktop unavailable: {exc}")
        root.withdraw()
        viewer = app.BrowserApp(root)
        self.addCleanup(viewer.close)
        return viewer

    def widgets(self, parent):
        for child in parent.winfo_children():
            yield child
            yield from self.widgets(child)

    def button(self, viewer, label):
        return next(w for w in self.widgets(viewer.body) if isinstance(w, app.ttk.Button) and w["text"] == label)

    def test_open_exact_choices_with_extra_wait_reset_and_forward(self):
        viewer = self.viewer()
        viewer.start = MagicMock()
        request = app.Request(URL)
        choices = [("tab", 'Specs & "sizes" 雪'), ("more", "Load more")]
        viewer.show(request, interactive(request, choices=choices))
        viewer.root.update()
        self.assertTrue(viewer.choice.instate(["readonly"]))
        self.assertTrue(viewer.delay.instate(["readonly"]))
        self.assertTrue(self.button(viewer, "Reset view").instate(["disabled"]))
        viewer.delay.current(3)
        self.button(viewer, "Reload view").invoke()
        viewer.start.assert_called_once_with(app.Request(URL, wait=3))
        for i in (1, 2, 2, 2):
            viewer.start.reset_mock()
            viewer.choice.current(i)
            viewer.choice.event_generate("<<ComboboxSelected>>")
            viewer.root.update()
            viewer.start.assert_not_called()
            self.button(viewer, "Open choice").invoke()
            request = app.Request(URL, reveal=(*request.reveal, choices[i-1][1]), wait=3)
            viewer.start.assert_called_once_with(request)
            viewer.show(request, interactive(request, choices=choices))
            self.assertEqual(viewer.delay.current(), 3)
        self.assertTrue(viewer.choice.instate(["disabled"]))
        self.assertIn("limit", viewer.choice.get())
        viewer.start.reset_mock()
        self.button(viewer, "Reset view").invoke()
        viewer.start.assert_not_called()
        self.assertEqual(viewer.history.current.request, app.Request(URL))
        self.assertEqual(viewer.delay.current(), 0)
        self.assertEqual(viewer.history.position, 0)
        viewer.move(1)
        self.assertEqual(viewer.history.current.request.reveal, (choices[0][1],))
        self.assertEqual(viewer.delay.current(), 3)
        viewer.start.assert_not_called()

    def test_open_choice_preserves_the_view_that_exposed_it(self):
        viewer = self.viewer()
        viewer.start = MagicMock()
        request = app.Request(URL, expand=True, scroll=2, wait=14)
        viewer.show(request, interactive(request, choices=[("more", "Load more")]))
        viewer.choice.current(1)
        viewer.choice.event_generate("<<ComboboxSelected>>")
        viewer.root.update()
        self.button(viewer, "Open choice").invoke()
        viewer.start.assert_called_once_with(
            app.Request(URL, expand=True, scroll=2, wait=14, reveal=("Load more",)))

    def test_show_in_view_is_distinct_from_local_find_and_clears_scroll(self):
        viewer = self.viewer()
        viewer.start = MagicMock()
        request = app.Request(URL, scroll=2, reveal=("Specs",))
        viewer.show(request, interactive(request))
        self.button(viewer, "Show in view").invoke()
        self.assertIn("phrase", viewer.status["text"])
        viewer.find_entry.insert(0, "x"*161)
        self.button(viewer, "Show in view").invoke()
        self.assertIn("160", viewer.status["text"])
        viewer.find_entry.delete(0, "end")
        viewer.find_entry.insert(0, "height")
        self.button(viewer, "Find next").invoke()
        self.assertIsNotNone(viewer.history.current.pages.match)
        viewer.start.assert_not_called()
        viewer.delay.current(2)
        self.button(viewer, "Show in view").invoke()
        focused = app.Request(URL, reveal=("Specs",), focus="height", wait=2)
        viewer.start.assert_called_once_with(focused)
        viewer.show(focused, interactive(focused, focused=True))
        self.assertEqual(viewer.find_entry.get(), "height")
        self.assertIsNotNone(viewer.history.current.pages.match)
        missing = app.Request(URL, focus="Nonexistent")
        viewer.show(missing, interactive(missing))
        self.assertIn("Could not locate", viewer.status["text"])
        self.assertIn("Height", viewer.history.current.pages.part)
        viewer.move(-1)
        self.assertEqual(viewer.find_entry.get(), "height")
        viewer.move(-1)
        self.assertEqual(viewer.find_entry.get(), "height")
        self.assertEqual(viewer.history.current.request.scroll, 2)

    def test_choice_states_on_dirty_address_new_page_pdf_and_clear(self):
        viewer = self.viewer()
        viewer.start = MagicMock()
        request = app.Request(URL, wait=3, reveal=("Specs",))
        viewer.show(request, interactive(request, choices=[("section", "Height")]))
        viewer.address.set(URL + "/new")
        for widget in (viewer.choice, viewer.delay, self.button(viewer, "Show in view"),
                       self.button(viewer, "Reset view"), self.button(viewer, "Reload view")):
            self.assertTrue(widget.instate(["disabled"]))
        viewer.reset_view()
        viewer.start.assert_not_called()
        viewer.submit()
        viewer.start.assert_called_once_with(app.Request(URL + "/new"))
        viewer.restore()
        self.assertTrue(viewer.choice.instate(["readonly"]))
        viewer.job = app.CliJob(request)
        viewer.sync()
        self.assertTrue(viewer.choice.instate(["disabled"]))
        self.assertTrue(viewer.delay.instate(["disabled"]))
        viewer.job = None
        viewer.sync()
        self.assertTrue(viewer.delay.instate(["readonly"]))
        viewer.show(app.Request(URL), response(url=URL, image=True, pdf=1))
        self.assertIsNone(viewer.choice)
        self.assertIsNone(viewer.delay)
        self.assertFalse(any(w["text"] == "Show in view" for w in self.widgets(viewer.tabs)
                             if isinstance(w, app.ttk.Button)))
        viewer.show(app.Request("news"), SEARCH)
        self.assertIsNone(viewer.choice)
        self.assertIsNone(viewer.delay)
        viewer.clear()
        self.assertIsNone(viewer.choice)
        self.assertIsNone(viewer.delay)

    def test_text_documents_support_screenshot_focus_without_interactive_controls(self):
        viewer = self.viewer()
        viewer.start = MagicMock()
        for media in ("text/plain", "text/csv", "application/json", "application/rss+xml"):
            with self.subTest(media=media):
                original = app.Request(URL)
                data = snapshot("Dimensions\nHeight 42 in")
                data["page"]["content_type"] = media
                viewer.show(original, data)
                self.assertIsNone(viewer.choice)
                self.assertIsNone(viewer.delay)
                viewer.find_entry.insert(0, "42 in")
                self.button(viewer, "Show in view").invoke()
                request = original.show_phrase("42 in")
                viewer.start.assert_called_once_with(request)
                focused = interactive(request, focused=True)
                focused["page"]["content_type"] = media
                viewer.show(request, focused)
                self.button(viewer, "Reset view").invoke()
                self.assertIs(viewer.history.current.data, data)
                viewer.start.assert_called_once()
                viewer.start.reset_mock()

    def test_reading_controls_fit_the_minimum_width_with_long_labels(self):
        viewer = self.viewer()
        root = viewer.root
        request = app.Request(URL)
        choices = [("tab", str(i).zfill(2) + "W" * 118) for i in range(32)]
        viewer.show(request, interactive(request, choices=choices, text="Snow\n" * 8000))
        width, height = root.minsize()
        root.geometry(f"{width}x{height}")
        root.update()
        # Withdrawn Tk roots can leave children at 1x1. Lay out the body at
        # the actual minimum width without showing a desktop window.
        viewer.body.grid_forget()
        viewer.body.place(x=0, y=0, width=width-40, height=height-215)
        root.update()
        self.assertEqual(root.state(), "withdrawn")
        self.assertGreater(viewer.choice.winfo_width(), 50)
        self.assertGreater(viewer.find_entry.winfo_width(), 20)
        for caption in ("Reset view", "Reload view", "Show in view", "Find next"):
            button = self.button(viewer, caption)
            self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth(), caption)
        details = [w for w in self.widgets(viewer.tabs) if isinstance(w, app.tk.Text)][-1]
        self.assertIn(choices[-1][1], details.get("1.0", "end"))

    def test_offline_controls_find_history_clear_and_close(self):
        viewer = self.viewer()
        root = viewer.root

        def button(label):
            return next(w for w in self.widgets(viewer.tabs) if isinstance(w, app.ttk.Button) and w["text"] == label)

        with patch.object(subprocess, "Popen") as worker:
            viewer.show(app.Request("news"), SEARCH)
            viewer.show(app.Request(URL), snapshot("Title 🌍\n" * 3000 + "Last paragraph"))
            root.update()
            self.assertEqual(root.state(), "withdrawn")
            self.assertEqual(viewer.original.width(), 1)
            preview = viewer.original
            pages = viewer.history.current.pages
            self.assertTrue(button("Previous").instate(["disabled"]))
            button("Next").invoke()
            self.assertEqual(pages.index, 1)
            button("Previous").invoke()
            self.assertEqual(pages.index, 0)
            viewer.tabs.select(2)
            viewer.focus_find()
            self.assertEqual(viewer.tabs.index("current"), 0)
            viewer.find_entry.insert(0, "last paragraph")
            button("Find next").invoke()
            reading = next(w for w in self.widgets(viewer.tabs) if isinstance(w, app.tk.Text))
            self.assertEqual(reading.get("found.first", "found.last"), "Last paragraph")
            self.assertIs(viewer.original, preview)
            self.assertEqual(len(viewer.history.visits), 2)
            viewer.move(-1)
            viewer.move(1)
            self.assertIs(viewer.history.current.pages, pages)
            self.assertEqual(viewer.find_entry.get(), "last paragraph")
            viewer.clear()
            self.assertIsNone(viewer.history.current)
            self.assertIsNone(viewer.find_entry)
            self.assertIsNone(viewer.original)
            self.assertEqual(viewer.address.get(), "")
            worker.assert_not_called()
        with patch.object(app, "CliJob") as job:
            viewer.start(app.Request(URL))
            self.assertIsNotNone(viewer.poll_id)
            self.doCleanups()
            job.return_value.cancel.assert_called_once_with()
            self.assertIsNone(viewer.poll_id)
            self.assertEqual(viewer.address.trace_info(), [])
            self.assertEqual(viewer.address.get(), "")


if __name__ == "__main__":
    unittest.main()
