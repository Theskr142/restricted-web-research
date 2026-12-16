(options) => {
    // SPDX-License-Identifier: GPL-2.0-or-later
    // Reading and bulk expansion are passive. Only an explicit reveal can
    // activate one eligible, unambiguously named content control.
    const limit = 512000;
    const clip = (s, n) => s.slice(0, n).replace(/[\ud800-\udfff]/gu, "");
    const compact = s => clip(s.replace(/\s+/g, " ").trim(), 240);
    const title = compact(document.title);
    const hidden = (el, style) =>
        el.hidden || el.inert || el.getAttribute("aria-hidden") === "true" ||
        style.display === "none" || style.visibility !== "visible" ||
        style.contentVisibility === "hidden" || style.opacity === "0" ||
        (style.height === "0px" && ["hidden", "clip"].includes(style.overflowY));
    function parentOf(el) {
        return el.assignedSlot || el.parentElement || el.getRootNode().host;
    }
    function childrenOf(el) {
        if (el.shadowRoot) return el.shadowRoot.childNodes;
        if (el.localName === "slot" && el.assignedNodes) {
            const assigned = el.assignedNodes();
            if (assigned.length) return assigned;
        }
        return el.childNodes;
    }
    function visible(el) {
        if (!el.checkVisibility()) return false;
        // checkVisibility alone includes children of collapsed, clipped panels.
        for (let parent = el; parent; parent = parentOf(parent)) {
            if (hidden(parent, getComputedStyle(parent))) return false;
        }
        return true;
    }
    const excluded = "area, form, [role=form], [contenteditable], [disabled], [aria-disabled=true]," +
        " input, select, textarea, label, [type=submit], [type=reset], [form], [formaction], [download]," +
        " dialog, [role=dialog], [role=alertdialog], [aria-modal=true]";
    function eligible(el) {
        if (el.form || !visible(el)) return false;
        for (let parent = el; parent; parent = parentOf(parent)) {
            if (parent.matches(excluded)) return false;
            if (parent.matches("a, [href]") && (parent !== el || !localTabPanel(el))) return false;
        }
        return true;
    }
    function panelOf(el) {
        const target = el.getAttribute("data-bs-target") || el.getAttribute("data-target") ||
            (el.localName === "a" ? el.getAttribute("href") : null);
        const id = el.getAttribute("aria-controls") || target?.replace(/^#/, "");
        if (!id || !/^[^\s#]+$/.test(id) || (target && target !== "#" + id && target !== id)) return null;
        const root = el.getRootNode();
        const panel = root.getElementById(id);
        // Resolve one local ID only. Never pass a page's selector to querySelector.
        return panel && root.querySelectorAll("#" + CSS.escape(id)).length === 1 ? panel : null;
    }
    function panelToggle(el) {
        const mode = el.getAttribute("data-bs-toggle") || el.getAttribute("data-toggle");
        return mode === "tab" || mode === "pill" || mode === "collapse" ? mode : null;
    }
    function contentPanel(panel, control) {
        return panel && panel.matches("section, div, article, aside, ul, ol, dl, nav, [role=tabpanel]") &&
            !panel.closest("a, form, button, input, textarea, select, [contenteditable], [inert]") &&
            !panel.contains(control);
    }
    function localTabPanel(el) {
        // Some tab widgets use a fragment link instead of a button. Only
        // expose an existing tab panel in the local DOM. Never activate a link.
        if (!el.matches("a[href]") || el.hasAttribute("target") ||
            !(el.matches("[role=tab]") || ["pill", "tab"].includes(panelToggle(el)))) return null;
        const href = el.getAttribute("href");
        if (!/^#[^#!/?\s][^#\s]*$/.test(href)) return null;
        const panel = panelOf(el);
        if (!contentPanel(panel, el) || href !== "#" + panel.id ||
            !panel.matches("[role=tabpanel], .tab-pane") ||
            panel.closest("[role=form], dialog, [role=dialog], [role=alertdialog]")) return null;
        return panel;
    }

    // The same composed tree drives labels, discovery and the text reader.
    // A slot replaces its fallback with assigned nodes, rather than appending
    // both copies or exposing light DOM that the component doesn't display.
    const normalized = s => s.replace(/\s+/g, " ").trim();
    const key = s => normalized(s).toLowerCase().toUpperCase();
    const invalidLabel = s => !s || s.length > 240 || (s.length > 120 && [...s].length > 120) ||
        /[\p{Cc}\p{Cf}\p{Cs}\u2028\u2029]/u.test(s);
    // Accessible names are hints, not proof of the effect of a site's script.
    // Exclude account and transaction controls even if styled as disclosures.
    const excludedAction = /\b(?:sign[\s-]*(?:in|out|up)|log[\s-]*(?:in|out)|register|account|password|subscribe|checkout|buy|purchase|cart|basket|payment|pay|donate|submit|send|save|post|publish|reply|share|like|follow|vote|add|edit|remove|delete|clear|reset|download|upload|cookies?|consent|accept|reject|allow|decline|agree|preferences|settings|actions|continue|confirm)\b/i;
    const moreContent = /^(?:read|show|load|see|view|display) (?:\d+ )?more(?: (?:results|items|articles|comments|reviews|products|posts|stories|entries|answers|details))?(?: \(\d+\))?[.\u2026]*$/i;
    function inPager(el) {
        for (let group = parentOf(el); group; group = parentOf(group)) {
            if (group.matches("[aria-roledescription=carousel], .pagination, .pager, .carousel") ||
                /\b(?:pages|pagination|carousel|slides?|gallery|page navigation)\b/i.test(group.getAttribute("aria-label") || "")) return true;
        }
        return false;
    }
    const names = new Map();
    const candidates = [];
    function controlKind(el, label, toggle, panel) {
        if (el.localName === "summary") {
            const details = el.parentElement;
            if (details?.localName === "details" && details.querySelector(":scope > summary") === el) return "section";
            return null;
        }
        if (panel?.closest("form, [role=form], dialog, [role=dialog], [role=alertdialog]")) return null;
        if (/^(?:next|previous|prev)$/i.test(label)) return !toggle && inPager(el) ? "next" : null;
        if (toggle) {
            if (!contentPanel(panel, el)) return null;
            return toggle === "collapse" ? "section" : "tab";
        }
        if (el.matches("[role=tab]")) return "tab";
        const popup = el.getAttribute("aria-haspopup");
        if (popup && !["true", "false", "menu"].includes(popup)) return null;
        if (popup === "menu" || panel?.matches("nav, [role=menu], [role=navigation]") ||
            /^(?:(?:open|toggle|expand|show|main|site|mobile|navigation) )*(?:menu|navigation|table of contents)$/i.test(label)) {
            return "menu";
        }
        if (moreContent.test(label)) return "more";
        if (/^(?:next|previous) (?:page|slide|image|photo|chapter|article|results)$/i.test(label)) return "next";
        if (el.matches("[aria-expanded=false], [aria-expanded=true]") || contentPanel(panel, el)) return "section";
        return null;
    }
    function discover(el, rendered) {
        if (!(el instanceof HTMLElement) || !eligible(el) || el.matches("[data-href], [data-url], [aria-pressed]") ||
            el.matches("button[role]:not([role=tab], [role=button])") ||
            !Array.from(el.getClientRects()).some(rect => rect.width && rect.height)) return;
        const labelledBy = el.getAttribute("aria-labelledby")?.trim().split(/\s+/).slice(0, 8);
        const reference = labelledBy?.map(id => el.getRootNode().getElementById(id)?.textContent || "").join(" ");
        const accessible = reference?.trim() || el.getAttribute("aria-label");
        const labels = [accessible || (!rendered.trim() && el.title), rendered].filter(Boolean).map(normalized).filter(Boolean);
        if (!labels.length || labels.some(s => invalidLabel(s) || excludedAction.test(s))) return;
        const label = labels[0];
        const toggle = panelToggle(el), panel = panelOf(el);
        const kind = controlKind(el, label, toggle, panel);
        if (!kind) return;
        const details = el.localName === "summary" ? el.parentElement : null;
        // A disclosure can also be open in pages that omit aria-expanded.
        // Avoid closing it when the selected content is already visible.
        const active = details?.open || el.matches("[aria-selected=true], [aria-expanded=true], [aria-current=page]") ||
            (toggle && panel?.matches(".active, .show") && visible(panel)) ||
            ((kind === "section" || kind === "menu") && !el.hasAttribute("aria-expanded") &&
             contentPanel(panel, el) && visible(panel));
        const local = el.localName === "a" ? localTabPanel(el) : null;
        const candidate = {el, label, kind, active: active || (local && visible(local)), details, local};
        for (const name of new Set(labels.map(key))) {
            names.set(name, names.has(name) ? null : candidate);
        }
        if (!candidate.active) candidates.push(candidate);
    }
    function reveal(label) {
        if (invalidLabel(label)) return {state: "missing"};
        const match = names.get(key(label));
        if (match === null) return {state: "ambiguous"};
        if (!match) return {state: "missing"};
        // Leave room below for the new panel. A load-more button can remove
        // itself when clicked, so establish the reading position first.
        match.el.scrollIntoView({block: "center", inline: "nearest", behavior: "instant"});
        if (match.active) return {state: "already"};
        if (match.local) {
            expand(match.el);
            if (!visible(match.local)) return {state: "missing"};
        } else if (match.details) match.details.open = true;
        else match.el.click();
        return {state: "applied"};
    }

    let expanded = 0;
    function expand(control) {
        if (!eligible(control)) return;
        if (control.localName === "details") {
            // Native accordion groups otherwise close earlier entries.
            control.removeAttribute("name");
            control.open = true;
            expanded++;
            return;
        }
        const panel = panelOf(control);
        if (!contentPanel(panel, control) || visible(panel)) return;
        panel.removeAttribute("hidden");
        panel.removeAttribute("aria-hidden");
        const style = getComputedStyle(panel);
        if (style.display === "none") panel.style.setProperty("display", "block", "important");
        if (style.visibility !== "visible") panel.style.setProperty("visibility", "visible", "important");
        if (style.opacity === "0") panel.style.setProperty("opacity", "1", "important");
        if (style.height === "0px") {
            panel.style.setProperty("max-height", "none", "important");
            panel.style.setProperty("height", "auto", "important");
        }
        if (visible(panel)) expanded++;
    }
    const root = document.body || document.documentElement;
    const revealing = typeof options.reveal === "string";
    const focusing = typeof options.focus === "string";
    if (!revealing && !focusing && options.expand === true) {
        let remaining = 100000;
        function expandTree(el, depth) {
            if (depth > 200 || el.nodeType !== Node.ELEMENT_NODE) return;
            if (el.matches("details:not([open]), [role=tab], button[aria-expanded=false], [role=button][aria-expanded=false]") ||
                (el.matches("button, [role=button], a") && panelToggle(el))) {
                expand(el);
            }
            for (const child of childrenOf(el)) {
                if (--remaining <= 0) break;
                expandTree(child, depth + 1);
            }
        }
        expandTree(root, 0);
    }
    const steps = Number.isInteger(options.scroll) ? Math.min(12, Math.max(0, options.scroll)) : 0;
    if (!revealing && !focusing && !options.preserveScroll) {
        window.scrollTo({top: steps * innerHeight, behavior: "instant"});
    }
    // Give lazy content time to arrive before walking a large document once.
    if (options.prepare && !revealing && !focusing) return {expanded};
    const links = [];
    const seen = new Set();
    const source = new URL(document.URL);
    const current = source.href;
    source.hash = "";
    let budget = limit - title.length;
    // Store chunks independently so deriving the label of a late button
    // doesn't flatten the entire preceding document on each visit.
    const chunks = [];
    let textLength = 0;
    let gap = "";
    let last = "";
    function separate(separator) {
        if (textLength && gap !== "\n") gap = separator;
    }
    const positions = [];
    function write(value, node, pre = false) {
        if (!value) return;
        if (gap && last !== "\n" && !(gap === " " && last === "\t")) {
            chunks.push(gap);
            textLength += gap.length;
            last = gap;
        }
        gap = "";
        const piece = value.slice(0, Math.max(0, budget - textLength));
        if (!piece) return;
        if (focusing && node) positions.push({node, pre, start: textLength, end: textLength + piece.length});
        chunks.push(piece);
        textLength += piece.length;
        last = piece[piece.length - 1];
    }
    function words(value, node) {
        if (/^\s/.test(value)) separate(" ");
        write(value.trim().replace(/\s+/g, " "), node);
        if (/\s$/.test(value)) separate(" ");
    }
    function recordLink(el, start) {
        if (links.length >= 80 || el.hasAttribute("download") ||
            !Array.from(el.getClientRects()).some(rect => rect.width && rect.height)) return;
        const href = el.getAttribute("href")?.trim();
        if (!href) return;
        let url;
        try {
            url = new URL(href, document.baseURI);
        } catch {
            return;
        }
        if (url.protocol !== "https:" || url.username || url.password || url.port) return;
        // Keep the link budget for pages the viewer can actually open. A
        // table of contents can contain hundreds of jumps on the current page.
        // The host independently validates all returned links.
        const route = /^#(?:\/|!)/.test(url.hash);
        if (!route) url.hash = "";
        if (url.href === (route ? current : source.href) || url.href.length > 2048 || seen.has(url.href)) return;
        if (source.protocol === "https:" && url.hostname !== source.hostname &&
            url.hostname !== "www." + source.hostname && source.hostname !== "www." + url.hostname) return;
        const label = compact(el.getAttribute("aria-label") || chunks.slice(start).join("") || el.title || "");
        if (!label) return;
        links.push({label, url: url.href});
        seen.add(url.href);
        budget -= label.length + url.href.length;
    }

    // Keep offsets in the displayed text, including when a phrase spans inline
    // elements. Map just the matched word back into the original text node.
    function focus(phrase, text) {
        if (!phrase.trim()) return {state: "missing"};
        const literal = phrase.trim().replace(/[.*+?^{}$()|[\]\\]/g, "\\$&");
        const found = new RegExp(literal, "iu").exec(text.replace(/\s/g, " "));
        if (!found) return {state: "missing"};
        const piece = positions.find(item => item.start <= found.index && found.index < item.end);
        if (!piece) return {state: "missing"};
        const {node, start, pre} = piece;
        const el = node.nodeType === Node.TEXT_NODE ? parentOf(node) : node;
        el.scrollIntoView({block: "center", inline: "nearest", behavior: "instant"});
        if (el === node) return {state: "applied"};
        let offset = found.index - start;
        if (!pre) {
            const raw = node.data;
            let cursor = raw.search(/\S/);
            for (let i = 0; i < offset; i++) {
                if (/\s/.test(raw[cursor])) while (/\s/.test(raw[cursor])) cursor++;
                else cursor++;
            }
            offset = cursor;
        }
        // Centering a block is insufficient for a long article or code sample.
        const range = document.createRange();
        range.setStart(node, offset);
        range.setEnd(node, offset + 1);
        for (let box = el; box && box !== document.scrollingElement; box = parentOf(box)) {
            if (box.scrollHeight <= box.clientHeight || !/^(auto|scroll)$/.test(getComputedStyle(box).overflowY)) continue;
            const rect = range.getBoundingClientRect();
            box.scrollBy({top: rect.top + rect.height / 2 - box.getBoundingClientRect().top - box.clientHeight / 2,
                          behavior: "instant"});
        }
        const rect = range.getBoundingClientRect();
        window.scrollBy({top: rect.top + rect.height / 2 - innerHeight / 2, behavior: "instant"});
        return {state: "applied"};
    }

    // Walk rendered content in document order. Keep native whitespace in code
    // and use tabs between table cells, including empty first and last cells.
    let visited = 0;
    let depthLimit = false;
    function visit(node, depth = 0, pre = false, cell = false) {
        if (depth > 200) {
            depthLimit = true;
            return;
        }
        if (textLength >= budget || ++visited > 100000) return;
        if (node.nodeType === Node.TEXT_NODE) {
            if (pre) write(node.data, node, true);
            else words(node.data, node);
            return;
        }
        if (node.nodeType !== Node.ELEMENT_NODE || node.isContentEditable ||
            node.matches("head, script, style, noscript, template, iframe, object, input, textarea, select, output, [role=textbox]")) return;
        const style = getComputedStyle(node);
        if (hidden(node, style)) return;
        const tag = node.localName;
        if (tag === "br") {
            if (pre) write("\n");
            else separate(cell ? " " : "\n");
            return;
        }
        const row = tag === "tr" || node.matches("[role=row]") || style.display === "table-row";
        const block = row || ["block", "flex", "grid", "list-item", "table", "table-caption"].includes(style.display);
        if (block) separate(cell ? " " : "\n");
        const start = chunks.length;
        if (node.matches("img, canvas, [role=img]")) {
            words(node.getAttribute("aria-label") || node.getAttribute("alt") || node.getAttribute("title") || "", node);
        } else if (tag === "details" && !node.open) {
            const summary = node.querySelector(":scope > summary");
            if (summary) visit(summary, depth + 1, pre, cell);
        } else if (row) {
            // Keep blank cells and column boundaries in ARIA grids and
            // CSS tables too, even when each cell is a block element.
            let first = true;
            for (const item of (tag === "tr" ? node.cells : childrenOf(node))) {
                if (textLength >= budget || visited > 100000) break;
                if (item.nodeType !== Node.ELEMENT_NODE) {
                    if (item.nodeType === Node.TEXT_NODE && item.data.trim()) visit(item, depth + 1, pre, true);
                    continue;
                }
                if (hidden(item, getComputedStyle(item))) continue;
                if (!first) {
                    if (gap === " ") gap = "";
                    write("\t");
                }
                visit(item, depth + 1, false, true);
                first = false;
            }
        } else {
            const preserve = ["pre", "pre-wrap", "break-spaces"].includes(style.whiteSpace);
            for (const child of childrenOf(node)) {
                if (textLength >= budget || visited > 100000) break;
                visit(child, depth + 1, preserve, cell);
            }
        }
        if (tag === "a") recordLink(node, start);
        if (!focusing && (tag === "summary" || tag === "button" || node.matches("[role=button], [role=tab]") ||
            (tag === "a" && panelToggle(node)))) {
            discover(node, chunks.slice(start).join(""));
        }
        if (block) separate(cell ? " " : "\n");
    }
    visit(root);
    const limited = depthLimit || textLength >= budget || visited > 100000;
    if (revealing) return limited ? {state: "missing"} : reveal(options.reveal);
    const text = clip(chunks.join(""), budget);
    if (focusing) return focus(options.focus, text);
    // If the traversal was truncated we cannot rule out a duplicate farther
    // down the document. Do not advertise an action we cannot uniquely select.
    const controls = [];
    if (!limited) {
        for (const item of candidates) {
            if (names.get(key(item.label)) === item) controls.push({kind: item.kind, label: item.label});
            if (controls.length === 32) break;
        }
    }
    return {
        title, text, links, expanded, controls, limited,
        scroll_y: Math.round(window.scrollY),
        document_height: (document.scrollingElement || document.documentElement).scrollHeight,
        viewport_height: window.innerHeight
    };
}
