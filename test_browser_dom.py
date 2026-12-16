# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the browser snapshot in isolated Chromium worlds using offline HTML."""
from importlib.util import find_spec
import json
from pathlib import Path
import unittest


@unittest.skipUnless(find_spec("playwright"), "optional Playwright package is absent")
class BrowserDomTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import Error, sync_playwright

        cls.script = Path(__file__).with_name("browser_dom.js").read_text(encoding="utf-8")
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        try:
            cls.browser = playwright.chromium.launch(headless=True, chromium_sandbox=True)
        except Error as exc:
            if "Executable doesn't exist" in str(exc):
                raise unittest.SkipTest("optional Playwright Chromium is absent") from exc
            raise
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        context = self.browser.new_context(
            offline=True, service_workers="block", viewport={"width": 800, "height": 400}
        )
        self.addCleanup(context.close)
        context.route("**/*", lambda route: route.abort())
        self.page = context.new_page()
        self.cdp = context.new_cdp_session(self.page)

    def snapshot(self, *, expand=False, scroll=0, prepare=False, **extra):
        frame = self.cdp.send("Page.getFrameTree")["frameTree"]["frame"]
        world = self.cdp.send("Page.createIsolatedWorld", {"frameId": frame["id"]})
        options = json.dumps({"expand": expand, "scroll": scroll, "prepare": prepare, **extra})
        result = self.cdp.send("Runtime.evaluate", {
            "expression": f"({self.script})({options})",
            "contextId": world["executionContextId"],
            "returnByValue": True,
        })
        self.assertNotIn("exceptionDetails", result)
        return result["result"]["value"]

    def test_readable_rendered_text(self):
        self.page.set_content("""
            <title>  Test   page  </title>
            <nav><a href="https://example.org/">Home</a></nav>
            <p>First <b>two</b> <em>three</em>.</p><p>Next<br>line</p>
            <pre>  sample
    indented

  done</pre>
            <table><tr><th>Part</th><th>Count</th></tr>
            <tr><td></td><td>5</td></tr><tr><td>A</td><td></td></tr></table>
            <p><img alt="Diagram"> <canvas aria-label="Chart"></canvas></p>
            <style>.gone {display: none}</style><script>/* omitted */</script>
            <div class="gone">unused</div><div hidden>unused</div>
            <div aria-hidden="true">unused</div><template>unused</template>
            <input value="unused"><textarea>unused</textarea><output>unused</output>
            <select><option>unused</option></select><div contenteditable>unused</div>
        """)
        result = self.snapshot()
        self.assertEqual(result["title"], "Test page")
        self.assertFalse(result["limited"])
        self.assertEqual(result["text"], (
            "Home\nFirst two three.\nNext\nline\n  sample\n    indented\n\n  done\n"
            "Part\tCount\n\t5\nA\t\nDiagram Chart"
        ))

    def test_expansion_requires_opt_in_and_never_clicks(self):
        self.page.set_content("""
            <details name="group"><summary>One</summary>First answer</details>
            <details name="group"><summary>Two</summary>Second answer</details>
            <button role="tab" aria-controls="tab.2">More</button>
            <div id="tab.2" role="tabpanel" hidden>Tab answer</div>
            <button type="button" aria-expanded="false" data-target="#extra">Expand</button>
            <section id="extra" style="display:none!important" aria-hidden="true">Extra answer</section>
            <span role="button" aria-expanded="false" aria-controls="clip">Expand clipped</span>
            <div id="clip" style="max-height:0;overflow:hidden">Clipped answer</div>
            <div style="height:0;overflow:hidden"><button role="tab" aria-controls="skip">Hidden</button></div>
            <button hidden aria-expanded="false" aria-controls="skip">Hidden</button>
            <form><button aria-expanded="false" aria-controls="skip">Submit</button></form>
            <a href="#skip" role="tab" aria-controls="skip">Anchor</a>
            <div id="skip" hidden>Unrelated</div>
            <script>
                window.actions = 0;
                for (const name of ["click", "submit"]) {
                    document.addEventListener(name, event => { actions++; event.preventDefault(); });
                }
            </script>
        """)
        before = self.snapshot()
        self.assertEqual(before["expanded"], 0)
        self.assertIn("One\nTwo", before["text"])
        self.assertNotIn("answer", before["text"])
        after = self.snapshot(expand=True)
        self.assertEqual(after["expanded"], 5)
        for prefix in ("First", "Second", "Tab", "Extra", "Clipped"):
            self.assertIn(prefix + " answer", after["text"])
        self.assertNotIn("Unrelated", after["text"])
        self.assertEqual(self.snapshot(expand=True)["expanded"], 0)
        self.assertEqual(self.page.evaluate("window.actions"), 0)
        self.assertEqual(self.page.url, "about:blank")

    def test_visible_link_labels_and_absolute_deduplicated_urls(self):
        self.page.set_content("""
            <base href="https://example.org/manual/">
            <nav><a href="intro">Read <b>intro</b><span hidden>unused</span></a></nav>
            <a href="https://example.org/manual/intro">Duplicate</a>
            <a href="/map"><img alt="Map"></a>
            <a href="https://example.com/" aria-label="Other site">Icon</a>
            <a href="/file" download>Download</a><a href="http://example.org/">HTTP</a>
            <a href="/empty" aria-label="Empty"></a>
            <div hidden><a href="/hidden">Hidden</a></div>
            <details><summary>More</summary><a href="more">More info</a></details>
        """ + '<a href="/' + "x" * 2050 + '">Long</a>')
        links = self.snapshot()["links"]
        self.assertEqual(links, [
            {"label": "Read intro", "url": "https://example.org/manual/intro"},
            {"label": "Map", "url": "https://example.org/map"},
            {"label": "Other site", "url": "https://example.com/"},
        ])
        self.assertEqual(self.snapshot(expand=True)["links"][-1]["url"],
                         "https://example.org/manual/more")

    def test_prepare_reveals_content_without_copying_the_entire_page_twice(self):
        self.page.set_content("<details><summary>Contents</summary>Details</details>" + "<span>More </span>" * 20000)
        self.assertEqual(self.snapshot(expand=True, prepare=True), {"expanded": 1})
        result = self.snapshot()
        self.assertIn("Details", result["text"])
        self.assertTrue(result["text"].endswith("More " * 19999 + "More"))

    def test_absolute_viewport_steps(self):
        self.page.set_content("<!doctype html><style>body{margin:0;height:6400px}</style>Top")
        for steps in (2, 0, 12):
            with self.subTest(steps=steps):
                result = self.snapshot(scroll=steps)
                self.assertEqual(result["viewport_height"], 400)
                self.assertEqual(result["document_height"], 6400)
                self.assertEqual(result["scroll_y"], steps * 400)
                self.assertEqual(result["text"], "Top")

    def test_reveal_leaves_room_for_the_new_panel_in_the_viewport(self):
        self.page.set_content("""
            <div style="height:1600px"></div>
            <button role="tab" onclick="this.nextElementSibling.hidden=false">Details</button>
            <div id="panel" hidden>Page-specific information</div>
            <div style="height:800px"></div>
        """)
        self.assertEqual(self.snapshot(reveal="Details"), {"state": "applied"})
        rect = self.page.locator("#panel").bounding_box()
        self.assertGreater(rect["y"], 0)
        self.assertLess(rect["y"] + rect["height"], 400)

    def test_local_tab_links_expose_existing_content_without_navigation_or_clicks(self):
        self.page.set_content("""
            <a role="tab" href="#spec" aria-controls="spec">Specifications</a>
            <a data-toggle="pill" href="#dimensions">Size</a>
            <a role="tab" href="https://example.org/#spec" aria-controls="spec">Elsewhere</a>
            <a role="tab" href="#spec" aria-controls="other">Different targets</a>
            <a role="tab" href="#other" target="_blank">New window</a>
            <a href="#other">Jump</a>
            <div role="tabpanel" id="spec" hidden>Stainless steel</div>
            <div class="tab-pane" id="dimensions" style="display:none">Width 30 inches</div>
            <div role="tabpanel" id="other" hidden>Unrelated text</div>
            <script>
              window.clicks = 0;
              document.addEventListener('click', e => { clicks++; e.preventDefault(); });
            </script>
        """)
        self.assertEqual(self.snapshot()["controls"], [
            {"kind": "tab", "label": "Specifications"}, {"kind": "tab", "label": "Size"}])
        self.assertEqual(self.snapshot(reveal="Size"), {"state": "applied"})
        self.assertIn("Width 30 inches", self.snapshot()["text"])
        self.assertEqual(self.snapshot(reveal="Size"), {"state": "already"})
        expanded = self.snapshot(expand=True)
        self.assertEqual(expanded["expanded"], 1)
        self.assertIn("Stainless steel", expanded["text"])
        self.assertNotIn("Unrelated text", expanded["text"])
        self.assertEqual(self.page.evaluate("clicks"), 0)
        self.assertEqual(self.page.url, "about:blank")

    def test_dynamic_grids_and_css_tables_keep_rows_and_empty_cells(self):
        self.page.set_content("""
            <div role="grid">
              <div role="row" style="display:flex"><div role="columnheader">Part</div>
                  <div role="columnheader">Size</div><div role="columnheader">Color</div></div>
              <div role="row"><div role="rowheader">Model <b>12</b></div>
                  <div role="gridcell"></div><div role="gridcell" hidden>Unused</div>
                  <div role="gridcell">Blue</div></div>
              <div role="row" hidden>Unavailable</div>
            </div>
            <div style="display:table">
              <div style="display:table-row"><div style="display:table-cell">SKU</div>
                  <div style="display:table-cell">Price</div></div>
            </div>
        """)
        self.assertEqual(self.snapshot()["text"], "Part\tSize\tColor\nModel 12\t\tBlue\nSKU\tPrice")

    def test_shadow_slots_use_display_order_and_exclude_unused_light_dom(self):
        self.page.set_content("""
            <catalog-card>
                <span slot="description">Steel finish</span>
                <span slot="model">ABC-123</span>
                <span slot="hidden">Hidden item</span>
                <span>Unused light DOM</span>
            </catalog-card>
            <script>
            const card = document.querySelector('catalog-card').attachShadow({mode:'open'});
            card.innerHTML = '<h2><slot name="model">No model</slot></h2>' +
                '<p><slot name="description"></slot></p>' +
                '<div hidden><slot name="hidden"></slot></div>' +
                '<slot name="extra"><span>Fallback item</span></slot>' +
                '<info-panel></info-panel>';
            card.querySelector('info-panel').attachShadow({mode:'open'}).innerHTML =
                '<p><a href="https://example.org/specs">Technical sheet</a></p>';
            </script>
        """)
        page = self.snapshot()
        self.assertEqual(page["text"], "ABC-123\nSteel finish\nFallback item\nTechnical sheet")
        self.assertEqual(page["links"], [{"url": "https://example.org/specs", "label": "Technical sheet"}])

    def test_shadow_tab_slot_and_lazy_load_more(self):
        self.page.set_content("""
            <reader-tabs><span slot="tab">Spec sheet</span></reader-tabs>
            <script>
            const root = document.querySelector('reader-tabs').attachShadow({mode:'open'});
            root.innerHTML = '<span id="info">Measurements</span>' +
                '<button role="tab" aria-labelledby="info" aria-selected="false"><slot name="tab"></slot></button>' +
                '<section></section>';
            const tab = root.querySelector('button'), panel = root.querySelector('section');
            window.steps = 0;
            tab.onclick = () => {
                steps++;
                tab.setAttribute("aria-selected", "true");
                panel.innerHTML = 'Width 30 inches<button>Load more results</button>';
                panel.querySelector("button").onclick = () => {
                    steps++;
                    setTimeout(() => { panel.innerHTML += '<p>Depth 24 inches</p>'; }, 10);
                };
            };
            </script>
        """)
        self.assertEqual(self.snapshot()["controls"], [{"kind": "tab", "label": "Measurements"}])
        self.assertEqual(self.snapshot(reveal="Spec"), {"state": "missing"})
        self.assertEqual(self.page.evaluate("window.steps"), 0)
        self.assertEqual(self.snapshot(reveal="SPEC   SHEET"), {"state": "applied"})
        self.assertEqual(self.snapshot(reveal="measurements"), {"state": "already"})
        middle = self.snapshot()
        self.assertIn("Width 30 inches", middle["text"])
        self.assertEqual(middle["controls"], [{"kind": "more", "label": "Load more results"}])
        self.assertEqual(self.snapshot(reveal="Load more results"), {"state": "applied"})
        self.page.get_by_text("Depth 24 inches").wait_for(timeout=2000)
        self.assertIn("Depth 24 inches", self.snapshot()["text"])
        self.assertEqual(self.page.evaluate("window.steps"), 2)

    def test_menu_sections_and_passive_shadow_expansion(self):
        self.page.set_content("""
            <details><summary>Warranty</summary>Five years</details>
            <button aria-expanded="false" aria-controls="site" onclick="this.ariaExpanded='true'; this.nextElementSibling.hidden=false">Menu</button>
            <nav id="site" hidden><a href="https://example.org/help">Help</a></nav>
            <div role="button" aria-expanded="false" onclick="this.ariaExpanded='true'; this.textContent='Notes added'">Notes</div>
            <info-box></info-box>
            <script>
                window.clicks = 0;
                document.addEventListener('click', () => clicks++);
                document.querySelector("info-box").attachShadow({mode:"open"}).innerHTML =
                    '<button role="tab" aria-controls="beta">Extra</button><div id="beta" hidden>Extra content</div>';
            </script>
        """)
        self.assertEqual(self.snapshot()["controls"], [
            {"kind": "section", "label": "Warranty"}, {"kind": "menu", "label": "Menu"},
            {"kind": "section", "label": "Notes"}, {"kind": "tab", "label": "Extra"},
        ])
        self.assertEqual(self.snapshot(reveal="Warranty"), {"state": "applied"})
        self.assertEqual(self.snapshot(reveal="Warranty"), {"state": "already"})
        self.assertIn("Five years", self.snapshot()["text"])
        self.assertEqual(self.page.evaluate("window.clicks"), 0)
        self.assertEqual(self.snapshot(reveal="Menu"), {"state": "applied"})
        self.assertEqual(self.snapshot(reveal="Menu"), {"state": "already"})
        self.assertEqual(self.snapshot()["links"][0]["label"], "Help")
        self.assertEqual(self.snapshot(reveal="Notes"), {"state": "applied"})
        self.assertIn("Notes added", self.snapshot()["text"])
        self.assertEqual(self.snapshot(expand=True, prepare=True), {"expanded": 1})
        self.assertIn("Extra content", self.snapshot()["text"])
        self.assertEqual(self.page.evaluate("window.clicks"), 2)

    def test_pagination_and_carousel_are_scoped(self):
        self.page.set_content("""
            <button>Previous</button><button>Continue</button>
            <nav aria-label="Pagination"><button aria-label="Next" onclick="this.textContent='Page two'">&gt;</button></nav>
            <div aria-roledescription="carousel"><button>Prev</button></div>
            <button aria-label="Next slide"></button>
        """)
        self.assertEqual(self.snapshot()["controls"], [
            {"kind": "next", "label": "Next"}, {"kind": "next", "label": "Prev"},
            {"kind": "next", "label": "Next slide"},
        ])
        self.assertEqual(self.snapshot(reveal="previous"), {"state": "missing"})
        self.assertEqual(self.snapshot(reveal="next"), {"state": "applied"})
        self.assertIn("Page two", self.snapshot()["text"])

    def test_bootstrap_toggles_need_one_matching_local_panel(self):
        self.page.set_content("""
            <button data-bs-toggle="tab" data-bs-target="#spec">Specs</button>
            <button role="tab" data-bs-toggle="pill" data-bs-target="#pricing">Prices</button>
            <button data-bs-toggle="collapse" data-bs-target="#faq">FAQ</button>
            <div hidden><button role="tab">Specs</button></div>
            <button data-bs-toggle="tab" data-bs-target="#none">Missing</button>
            <button data-bs-toggle="tab" data-bs-target="#info" aria-controls="spec">Conflicting</button>
            <button data-bs-toggle="collapse" data-bs-target="#duplicate">Duplicate</button>
            <a data-bs-toggle="tab" href="#faq">Skip link</a>
            <form><button data-bs-toggle="tab" data-bs-target="#faq">Skip form</button></form>
            <div hidden id="spec">Weight</div><div hidden id="pricing">List price</div>
            <div hidden id="faq">Return period</div><div hidden id="info">Other</div>
            <div hidden id="duplicate">One</div><div hidden id="duplicate">Two</div>
            <script>
                window.toggles = 0;
                document.addEventListener("click", e => {
                    toggles++;
                    const panel = document.querySelector(e.target.dataset.bsTarget);
                    panel.hidden = false;
                    panel.classList.add("show");
                });
            </script>
        """)
        self.assertEqual(self.snapshot()["controls"], [
            {"kind": "tab", "label": "Specs"}, {"kind": "tab", "label": "Prices"},
            {"kind": "section", "label": "FAQ"},
        ])
        self.assertEqual(self.snapshot(reveal="Specs"), {"state": "applied"})
        self.assertEqual(self.snapshot(reveal="Specs"), {"state": "already"})
        self.assertEqual(self.snapshot(reveal="FAQ"), {"state": "applied"})
        self.assertIn("Weight", self.snapshot()["text"])
        after = self.snapshot(expand=True)
        self.assertIn("List price", after["text"])
        self.assertIn("Return period", after["text"])
        self.assertNotIn("Other", after["text"])
        self.assertEqual(after["expanded"], 1)
        self.assertEqual(self.page.evaluate("toggles"), 2)

    def test_ambiguous_names_and_rendered_aliases_do_not_activate(self):
        self.page.set_content("""
            <button role="tab" aria-label="Measurements">Specs</button>
            <details><summary>  sPeCs  </summary>No</details>
            <button>Read more</button><button>READ MORE</button>
            <script>window.actions=0; document.addEventListener("click", () => actions++)</script>
        """)
        self.assertEqual(self.snapshot()["controls"], [{"kind": "tab", "label": "Measurements"}])
        for label in ("read more", "specs"):
            self.assertEqual(self.snapshot(reveal=label), {"state": "ambiguous"})
        self.assertEqual(self.page.evaluate("actions"), 0)
        self.assertFalse(self.page.evaluate("document.querySelector('details').open"))

    def test_reveal_leaves_an_open_section_open_without_an_aria_state(self):
        self.page.set_content("""
            <button aria-controls="sizes" onclick="this.nextElementSibling.hidden=true">Size guide</button>
            <section id="sizes">Dimensions</section>
            <button aria-controls="changes" aria-expanded="false">Address</button>
            <form id="changes" hidden><input></form>
        """)
        self.assertEqual(self.snapshot()["controls"], [])
        self.assertEqual(self.snapshot(reveal="Size guide"), {"state": "already"})
        self.assertIn("Dimensions", self.snapshot()["text"])
        self.assertEqual(self.snapshot(reveal="Address"), {"state": "missing"})

    def test_irrelevant_or_unavailable_controls_do_not_become_actions(self):
        self.page.set_content("""
            <form id="f"><button role="tab">Billing</button></form>
            <button form="f" type="button">Show more</button>
            <button type="submit" aria-expanded="false">Order</button>
            <button disabled role="tab">Disabled</button>
            <button hidden>Load more</button>
            <a role="tab" href="#somewhere">Reference</a>
            <button>Next</button><button aria-expanded="false">Continue</button>
            <button role="tab">Sign-in</button><button aria-expanded="false">Accept cookies</button>
            <button role="tab" aria-label="Add to cart">Specs</button>
            <button role="tab" aria-label="More">Delete</button>
            <button aria-haspopup="dialog" aria-expanded="false">Checkout</button>
            <div style="opacity:0"><button>Read more</button></div>
            <div role="dialog" aria-label="Cookie options"><button aria-expanded="false">Manage</button></div>
            <button role="switch" aria-expanded="false">Camera</button>
            <form><component-nav></component-nav></form>
            <script>
                document.querySelector('component-nav').attachShadow({mode:'open'}).innerHTML =
                    '<button role="tab">Details</button>';
                window.actions=0; document.addEventListener('click',() => actions++);
            </script>
        """)
        self.assertEqual(self.snapshot()["controls"], [])
        for label in ["Billing", "Show more", "Order", "Disabled", "Load more", "Reference", "Next",
                      "Continue", "Sign-in", "Accept cookies", "Specs", "More", "Checkout", "Read more",
                      "Manage", "Camera", "Details"]:
            with self.subTest(label=label):
                self.assertEqual(self.snapshot(reveal=label), {"state": "missing"})
        self.assertEqual(self.page.evaluate("actions"), 0)

    def test_controls_limit_excludes_duplicates_beyond_first_page_and_bad_labels(self):
        self.page.set_content('<button role="tab">Unclear\u202e title</button>' +
                              '<button role="tab">Tab\u0001 code</button>' +
                              '<button role="tab">' + ('x' * 121) + '</button>' +
                              ''.join(f'<button role="tab">Panel {i}</button>' for i in range(38)) +
                              '<button role="tab">PANEL 0</button>')
        expected = [{"kind": "tab", "label": f"Panel {i}"} for i in range(1, 33)]
        self.assertEqual(self.snapshot()["controls"], expected)
        self.assertEqual(self.snapshot(reveal="Panel 0"), {"state": "ambiguous"})

    def test_control_label_lengths_use_characters_and_clipped_documents_cannot_guess(self):
        label = "Measurements sheet" + "📐" * 102
        self.assertEqual(len(label), 120)
        self.page.set_content(f'<details><summary>{label}</summary>Dimensions</details>'
                              f'<button role="tab">{label}!</button>')
        self.assertEqual(self.snapshot()["controls"], [{"kind": "section", "label": label}])
        self.assertEqual(self.snapshot(reveal=label), {"state": "applied"})
        self.page.set_content('<button>Read more</button><pre>' + "x" * 513000 + '</pre><button>Read more</button>')
        self.assertEqual(self.snapshot()["controls"], [])
        self.assertEqual(self.snapshot(reveal="Read more"), {"state": "missing"})

    def test_focus_inline_phrase_keeps_scroll_and_ignores_hidden_text(self):
        self.page.set_content("""
            <!DOCTYPE html>
            <div hidden>Final [2].+$ results</div>
            <div style="height:1800px"></div>
            <p id="target">Long    prefix of    Final <b>[2].+$</b> results</p>
            <div style="height:1600px"></div>
        """)
        self.assertEqual(self.snapshot(focus="Final .* results"), {"state": "missing"})
        self.assertEqual(self.snapshot(focus="final [2].+$ RESULTS"), {"state": "applied"})
        y = self.page.evaluate("scrollY")
        self.assertGreater(y, 1400)
        self.assertEqual(self.snapshot(preserveScroll=True)["scroll_y"], y)
        self.assertEqual(self.snapshot()["scroll_y"], 0)

    def test_focus_long_code_sample_inside_scrolling_shadow_panel(self):
        lines = "".join(f"Line {i:04d}\n" for i in range(110))
        self.page.set_content('<main-panel></main-panel><script>document.querySelector("main-panel")'
                              '.attachShadow({mode:"open"}).innerHTML=' + json.dumps(
                                  '<pre style="height:120px;overflow:auto;line-height:20px">' + lines + '</pre>') +
                              ';</script>')
        self.assertEqual(self.snapshot(focus="line 0097"), {"state": "applied"})
        top = self.page.locator("pre").evaluate("el => el.scrollTop")
        self.assertGreater(top, 1820)
        self.assertLess(top, 1940)

    def test_application_routes_retain_hashes_while_ordinary_anchors_do_not(self):
        base = "https://example.org/app"
        body = """
            <a href="#/home">Same view</a><a href="#notes">Local link</a>
            <a href="#/about">About</a><a href="#!/team">Team</a>
            <a href="/book#header">Book</a><a href="https://example.com/#/items">Other host</a>
        """
        self.page.route(base, lambda route: route.fulfill(status=200, content_type="text/html", body=body))
        self.page.goto(base + "#/home")
        self.assertEqual(self.snapshot()["links"], [
            {"label": "About", "url": base + "#/about"},
            {"label": "Team", "url": base + "#!/team"},
            {"label": "Book", "url": "https://example.org/book"},
        ])

    def test_table_of_contents_and_external_references_leave_room_for_another_chapter(self):
        url = "https://example.org/manual"
        body = "<!doctype html><title>Book</title>" + "".join(
            f'<a href="#part{i}">Chapter {i}</a><a href="https://example.com/{i}">Reference</a>'
            for i in range(100))
        body += ('<a href="/next#one">Next chapter</a><a href="/next#two">Second heading</a>'
                 '<a href="https://www.example.org/appendix">Appendix</a>')
        self.page.route(url, lambda route: route.fulfill(status=200, content_type="text/html", body=body))
        self.page.goto(url)
        result = self.snapshot()
        self.assertIn("Chapter 99", result["text"])
        self.assertEqual(result["links"], [
            {"label": "Next chapter", "url": "https://example.org/next"},
            {"label": "Appendix", "url": "https://www.example.org/appendix"},
        ])

    def test_string_and_link_limits_preserve_unicode(self):
        long_label = "a" * 239 + "🌍" + "b" * 10
        links = "".join(f'<a href="https://example.org/{i}">{long_label}</a>' for i in range(82))
        self.page.set_content(f"<title>{long_label}</title>" + links + "<pre>" + "é" * 520000 + "</pre>")
        result = self.snapshot()
        self.assertEqual(result["title"], "a" * 239)
        self.assertEqual(len(result["links"]), 80)
        size = len(result["title"]) + len(result["text"].encode("utf-16-le")) // 2
        for link in result["links"]:
            self.assertEqual(link["label"], "a" * 239)
            size += len(link["url"]) + len(link["label"])
        self.assertEqual(size, 512000)
        self.assertTrue(result["limited"])


if __name__ == "__main__":
    unittest.main()
