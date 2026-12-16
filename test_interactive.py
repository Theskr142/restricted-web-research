# SPDX-License-Identifier: GPL-2.0-or-later
"""Interactive public reading, using synthetic responses only."""
from contextlib import redirect_stderr
from io import StringIO
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import browser_worker as worker
import page_reader
import research
from test_browser_worker import URL, OPTIONS, snapshot
from test_browser_pdf import sample_pdf


class Catalogue(worker.OfflineSample):
    """An application with hash routes, delayed content and a lazy tab."""
    def document(self, url):
        return self.resource(url.partition("#")[0], "text/html", b"""<!doctype html>
          <meta charset=utf-8><title>Parts catalogue</title>
          <h1 id=where></h1><a href="#/next">Next item</a>
          <product-card><span slot="name">Widget XL</span></product-card>
          <div style="height:1650px"></div>
          <div id=content></div>
          <div style="height:500px"></div>
          <script>
          document.getElementById("where").textContent = "Route " + location.hash;
          let root = document.querySelector('product-card').attachShadow({mode:"open"});
          root.innerHTML = '<slot name="name"></slot><button role="tab" aria-controls="content">Specifications</button>';
          root.querySelector("button").onclick = async function() {
            this.setAttribute("aria-selected","true");
            let data = await (await fetch("/spec.json")).json();
            const box = document.getElementById("content");
            box.textContent = data.model;
            const button = document.createElement("button");
            button.textContent = "Load more";
            button.onclick = () => {
              const element = document.createElement("p");
              element.textContent = "Additional row " + (box.querySelectorAll("p").length+1);
              box.append(element);
            };
            box.append(button);
          };
          setTimeout(() => {
            const status = document.createElement('p'); status.textContent='Late update';
            document.body.append(status);
          }, 1750);
          </script>""")

    def asset(self, url, kind):
        if url == URL + "spec.json" and kind in ("fetch", "xhr"):
            return self.resource(url, "application/json", b'{"model":"Part XL-42"}')
        raise research.ResearchError("Unsupported example asset.")


class OptionTests(unittest.TestCase):
    def parse(self, *params):
        with patch.object(sys, "argv", ["research.py", *params]):
            return research.parse_args()

    def test_cli_round_trip(self):
        opts = ["--browse", "--reveal=More sizes", "--reveal=- Details", "--focus=ABC \u96ea", "--wait", "3"]
        args = self.parse(*opts)
        cmd, _ = research.session_command(args.codex, args.timeout, args.provider, args.offset,
                                          browser_options=args.browser_options)
        session = self.parse(*cmd[cmd.index("--worker-session"):])
        self.assertEqual(session.browser_options, dict(OPTIONS, reveal=["More sizes", "- Details"],
                                                        focus="ABC \u96ea", wait=3))

    def test_invalid_options_stop_before_worker_launch(self):
        cases = [["--focus", "x"], ["--read-page", "--wait", "2"], ["--reveal", "Menu"],
                 ["--browse", "--wait", "-1"], ["--browse", "--wait", "21"],
                 ["--browse", "--focus", ""], ["--browse", "--focus", "a"*161],
                 ["--browse", "--scroll", "2", "--focus", "Unavailable"],
                 ["--browse", "--reveal", "a\nb"], ["--browse", "--reveal", "a"*121],
                 ["--browse", "--pdf-page", "1", "--reveal", "Details"],
                 ["--browse", "--self-test", "--reveal", "Menu"], ["--browse"]+["--reveal=More"]*5]
        for params in cases:
            with self.subTest(params=params), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as e:
                self.parse(*params)
            self.assertEqual(e.exception.code, 2)

    def test_wait_is_zero_by_default_and_can_cover_late_results(self):
        self.assertEqual(self.parse("--browse").browser_options.get("wait", 0), 0)
        self.assertEqual(self.parse("--browse", "--wait", "20").browser_options["wait"], 20)

    def test_invalid_view_types(self):
        for change in (dict(wait=True),dict(reveal="Menu"),dict(reveal=[None]),dict(reveal=[" "]),
                       dict(reveal=["\u2066"]),dict(reveal=[1]),dict(focus=None),dict(focus=3)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                research.validate_browser_options(dict(OPTIONS, **change), 0)

    def test_direct_links_preserve_application_routes_and_omit_jumps(self):
        target = URL + "#/catalog"
        links = [{"label": "View", "url": URL+x} for x in ("#intro","#/catalog","#!/help","#/catalog")]
        self.assertEqual([x["url"] for x in worker.links_for(URL, links)], [target, URL+"#!/help"])
        self.assertEqual(research.browser_url(URL+"#chapter"), URL)

    def test_result_acknowledges_steps_and_checks_controls(self):
        fetch = worker.OfflineSample()
        doc = fetch.document(URL)
        opts = dict(OPTIONS,reveal=["Menu"],focus="Missing")
        valid = snapshot(controls=[{"label":"More results", "kind":"more"}],applied=["Menu"],focused=False)
        obj = worker.result(valid,doc,URL,0,opts,fetch,0)
        self.assertTrue(any("not found" in msg for msg in obj["limitations"]))
        for updates in [dict(applied=[]),dict(focused=1),dict(controls=[{"label":"", "kind":"tab"}]),
                        dict(controls=[{"label":"A", "kind":"other"}]),
                        dict(controls=[{"label":"More","kind":"more"},{"label":"more","kind":"tab"}]),
                        dict(controls=[{"label":str(n),"kind":"section"} for n in range(33)])]:
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                worker.result(dict(valid,**updates),doc,URL,0,opts,fetch,0)
        with self.assertRaises(ValueError):
            worker.result(snapshot(),doc,URL,0,opts,fetch,0)

    def test_scripted_placeholder_warns_about_incomplete_results(self):
        fetch = worker.OfflineSample()
        doc = fetch.document(URL)
        def limitations(text, wait=0):
            view = snapshot(text, controls=[], applied=[], focused=False)
            data = worker.result(view, doc, URL, 0, dict(OPTIONS, wait=wait), fetch, 0)
            return " ".join(data["limitations"])
        self.assertIn("extra wait", limitations("Next page"))
        self.assertIn("Very little text", limitations("Next page", wait=20))
        self.assertNotIn("extra wait", limitations("Next page", wait=20))
        self.assertNotIn("Very little text", limitations("Row of loaded data\n" * 20))

    def test_pdf_options_report_the_actual_problem(self):
        class PDF(worker.OfflineSample):
            def document(self, url):
                return self.resource(url,"application/pdf",sample_pdf())
        for changes in [dict(reveal=["Menu"]),dict(wait=3),dict(focus="Title")]:
            with self.subTest(changes=changes), self.assertRaisesRegex(research.ResearchError,"PDF page"):
                worker.browse(URL,0,dict(OPTIONS,**changes),PDF(),qemu=Path("fake"))

    def test_structured_sources_are_inert_and_keep_their_content_type(self):
        value = "<b>Markup</b>\n<table>Not an HTML page</table>"
        for media in ("application/json", "application/ld+json", "application/geo+json", "text/markdown",
                      "application/atom+xml", "text/csv", "text/tab-separated-values", "text/xml"):
            with self.subTest(media=media):
                page = page_reader.extract(URL,0,media,"utf-8",value.encode(),0)
                result = research.page_result(page,URL,0)
                self.assertEqual(result["page"]["text"],value)
                self.assertEqual(result["page"]["content_type"],media)


@unittest.skipUnless(os.environ.get("RWR_TEST_BROWSER")=="1", "Optional installed browser test")
class GuestTests(unittest.TestCase):
    def test_choice_that_appears_only_after_scrolling_can_be_replayed(self):
        class Lazy(worker.OfflineSample):
            def document(self, url):
                return self.resource(url, "text/html", b"""<!doctype html><h1>Public results</h1>
                  <div style="height:900px"></div><div id="list"></div><div style="height:1200px"></div>
                  <script>
                  window.addEventListener('scroll', function() {
                    const list = document.getElementById("list");
                    if (window.scrollY < 400 || list.childNodes.length) return;
                    const more = document.createElement("button");
                    more.textContent = "Load more";
                    more.onclick = () => { list.innerHTML = "<p>Item 11</p>" };
                    list.append(more);
                  });
                  </script>""")

        opts = dict(OPTIONS, scroll=1)
        first = worker.browse(URL, 0, opts, Lazy())["page"]
        self.assertEqual(first["controls"], [{"kind": "more", "label": "Load more"}])
        result = worker.browse(URL, 0, dict(opts, reveal=["Load more"]), Lazy())["page"]
        self.assertIn("Item 11", result["text"])
        self.assertEqual(result["applied"], ["Load more"])

    def test_web_component_hash_route_fetch_and_repeated_actions(self):
        url = URL + "#/item/7"
        reveal = ["Specifications", "Load more", "Load more"]
        opts = dict(OPTIONS, reveal=reveal, focus="Additional row 2", screenshot=True, wait=1)
        data = worker.browse(url,0,opts,Catalogue(),all_text=True)
        page = data["page"]
        for item in ("Route #/item/7","Widget XL","Part XL-42","Additional row 1","Additional row 2","Late update"):
            self.assertIn(item,page["text"])
        self.assertEqual(page["source_url"],url)
        self.assertEqual(page["applied"],reveal)
        self.assertTrue(page["focused"])
        self.assertGreater(page["scroll_y"],800)
        self.assertEqual(page["links"],[{"label":"Next item","url":URL+"#/next"}])
        self.assertIn({"kind":"more","label":"Load more"},page["controls"])
        self.assertEqual(data["receipt"]["requests"],2)
        self.assertTrue(data["image"])

    def test_delayed_page_and_missing_focus_stay_passive(self):
        data = worker.browse(URL,0,dict(OPTIONS,wait=2,focus="Unmatched text"),Catalogue())
        self.assertFalse(data["page"]["focused"])
        self.assertEqual(data["page"]["applied"],[])
        self.assertIn("Late update",data["page"]["text"])
        self.assertIn({"kind":"tab","label":"Specifications"},data["page"]["controls"])
        self.assertNotIn("Part XL-42",data["page"]["text"])
        self.assertEqual(data["receipt"]["requests"],1)

    def test_structured_data_is_displayed_as_text(self):
        class Data(worker.OfflineSample):
            def document(self, url):
                return self.resource(url,"application/json",b'{"content":"<b>Example</b>"}')
        page = worker.browse(URL,0,OPTIONS,Data())["page"]
        self.assertIn("<b>Example</b>",page["text"])
        self.assertEqual(page["content_type"],"application/json")


if __name__ == "__main__":
    unittest.main()
