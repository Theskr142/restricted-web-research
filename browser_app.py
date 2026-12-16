# SPDX-License-Identifier: GPL-2.0-or-later
"""Optional desktop viewer for the research CLI. It stores no browsing history on disk."""
from bisect import bisect_right
from dataclasses import dataclass, replace
import json
from pathlib import Path
import re
import subprocess
import sys
import threading

try:
    import tkinter as tk
    from tkinter import font, ttk
except ImportError:
    tk = None


CLI = Path(__file__).resolve().with_name("research.py")
if sys.flags.isolated:
    sys.path.insert(0, str(CLI.parent))
try:
    import research
except ImportError:
    research = None


HISTORY_LIMIT = 12
CHOICE_LIMIT = 4
WAIT_LIMIT = research.BROWSER_WAIT if research is not None else 20
FOCUS_CHARS = 160
CONTROL_NAMES = {"tab": "Tab", "section": "Section", "more": "More", "next": "Next", "menu": "Menu"}
PAPER, SURFACE, EDGE = "#ffffff", "#f2f5f8", "#d7e0e8"
INK, MUTED, ACCENT, ERROR = "#172b40", "#50667a", "#006d67", "#ad332b"


@dataclass(frozen=True)
class Request:
    value: str
    expand: bool = False
    scroll: int = 0
    pdf_page: int | None = None
    reveal: tuple[str, ...] = ()
    wait: int = 0
    focus: str = ""

    @property
    def browsing(self):
        return self.value.lower().startswith("https://")

    @classmethod
    def parse(cls, text):
        request = cls(text.strip())
        if not request.value:
            raise ValueError("Enter public keywords or a public HTTPS address.")
        if not request.browsing and re.match(r"(?i)^(?:[a-z][a-z0-9+.-]*://|https?:|file:|mailto:)", request.value):
            raise ValueError("Use an HTTPS address to open a page.")
        return request

    def browser_options(self):
        options = dict(screenshot=True, expand=False, scroll=0, pdf_page=self.pdf_page or 1)
        if self.pdf_page is None:
            options.update(expand=self.expand, scroll=self.scroll)
            if self.reveal:
                options["reveal"] = list(self.reveal)
            if self.wait:
                options["wait"] = self.wait
            if self.focus:
                options["focus"] = self.focus
        return options

    def command(self):
        command = [sys.executable, "-I", str(CLI)]
        if not self.browsing:
            return [*command, "--provider", "mwmbl"]
        command.extend(("--browse", "--screenshot", "--all-text"))
        if self.pdf_page is not None:
            return [*command, "--pdf-page", str(self.pdf_page)]
        if self.expand:
            command.append("--expand")
        if self.scroll:
            command.extend(("--scroll", str(self.scroll)))
        # The value stays attached even when a page label starts with a dash.
        command.extend("--reveal=" + label for label in self.reveal)
        if self.wait:
            command.extend(("--wait", str(self.wait)))
        if self.focus:
            command.append("--focus=" + self.focus)
        return command

    def show_phrase(self, phrase):
        phrase = phrase.strip()
        if not phrase:
            raise ValueError("Enter a phrase in the Text tab to show it in the screenshot.")
        if not research.view_label(phrase, FOCUS_CHARS):
            raise ValueError(f"Use one line of up to {FOCUS_CHARS} characters for the screenshot.")
        return replace(self, focus=phrase, scroll=0)

    def turn(self, page, step):
        """Return the adjacent viewport or PDF page, if available."""
        if page.get("page_number") is not None:
            number = page["page_number"] + step
            if 1 <= number <= page["page_count"]:
                return Request(self.value, pdf_page=number)
        elif page.get("viewport_height", 0) > 0:
            view = self.scroll + step
            if self.focus or (self.reveal and not self.scroll):
                # Centering a phrase or opening a panel can place the view
                # between steps, far from the top of the document.
                above, remainder = divmod(page["scroll_y"], page["viewport_height"])
                view = above + step + int(step < 0 and remainder != 0)
            if 0 <= view <= 12 and (step < 0 or page["scroll_y"] + page["viewport_height"] < page["document_height"]):
                target = replace(self, scroll=view, focus="")
                return target if target != self else None
        return None


class TextPages:
    """Local sections of one snapshot. Avoid asking Tk to wrap enormous single lines."""

    def __init__(self, text):
        self.text = text
        self.starts = [0]
        self.index = 0
        self.query = ""
        self.match = None
        # Keep normal paragraphs together. Tk can take seconds to locate a
        # word at the end of a long, wrapped line, even with only a few MB.
        for line in re.finditer(r"[^\n]{1,4096}\n?|\n", text):
            if line.end() - self.starts[-1] > research.PAGE_CHARS or (
                    line.start() and text[line.start() - 1] != "\n"):
                self.starts.append(line.start())

    @property
    def part(self):
        start = self.starts[self.index]
        end = self.starts[self.index + 1] if self.index + 1 < len(self.starts) else len(self.text)
        if self.match:
            end = max(end, self.match.end())  # Show a whole match that crosses a section break.
        return self.text[start:end]

    def turn(self, step):
        if 0 <= self.index + step < len(self.starts):
            self.index += step
            self.match = None

    def find(self, query):
        """Find the next literal match across the snapshot, wrapping once."""
        start = self.match.end() if self.match and self.query == query else self.starts[self.index]
        self.query = query
        if not query:
            self.match = None
            return
        pattern = re.compile(re.escape(query), re.IGNORECASE)
        self.match = pattern.search(self.text, start)
        if start and not self.match:
            self.match = pattern.search(self.text)
        if self.match:
            self.index = bisect_right(self.starts, self.match.start()) - 1


@dataclass
class Visit:
    request: Request
    data: dict
    pages: TextPages | None = None


class History:
    def __init__(self):
        self.visits = []
        self.position = -1

    @property
    def current(self):
        return self.visits[self.position] if self.position >= 0 else None

    def push(self, request, data):
        del self.visits[self.position + 1:]
        pages = TextPages(data["page"]["text"]) if request.browsing else None
        if pages and request.focus:
            pages.find(request.focus)
        self.visits.append(Visit(request, data, pages))
        del self.visits[:-HISTORY_LIMIT]
        self.position = len(self.visits) - 1

    def can_move(self, step):
        return 0 <= self.position + step < len(self.visits)

    def original(self):
        """Locate the base snapshot for this run of consecutive views of one address."""
        if self.current:
            base = Request(self.current.request.value)
            for index in range(self.position - 1, -1, -1):
                previous = self.visits[index].request
                if previous.value != base.value:
                    break
                if previous == base:
                    return index - self.position
        return None

    def adjacent(self, request):
        """Reuse a previously rendered neighboring view, including the default first PDF page."""
        for step in (-1, 1):
            if self.can_move(step):
                visit = self.visits[self.position + step]
                if visit.request == request or (request.pdf_page == 1 and visit.request == replace(request, pdf_page=None)
                                                 and visit.data["page"].get("page_number") == 1):
                    return step
        return None


class CliJob(threading.Thread):
    """No Tk calls on this thread. The window polls for completion on its own event loop."""

    def __init__(self, request):
        super().__init__()
        self.request = request
        self.cancelled = threading.Event()
        self.process = None
        self.result = self.error = None

    def cancel(self):
        self.cancelled.set()
        process = self.process
        if process is not None:
            try:
                process.kill()  # Closing the CLI's lifetime pipe also stops its worker.
            except OSError:
                pass

    def run(self):
        if self.cancelled.is_set():
            return
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        try:
            payload = self.request.value.encode("utf-8")
            with subprocess.Popen(self.request.command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, creationflags=flags, shell=False) as process:
                self.process = process
                if self.cancelled.is_set():  # Stop may have arrived during process creation.
                    self.cancel()
                out, err = process.communicate(payload)
            if self.cancelled.is_set():
                return
            if process.returncode:
                message = json.loads(err)["error"] if process.returncode == 1 else "Check your research CLI version."
                if not research.answer_text(message).strip():
                    raise ValueError
                self.error = message
            else:
                data = json.loads(out)
                if self.request.browsing:
                    research.validate_browser_result(data, self.request.value, 0, self.request.browser_options(),
                                                     all_text=True)
                else:
                    count = research.validate_search_results({"results": data["results"],
                                                              "limitations": data["limitations"]})
                    if data["receipt"] != research.search_receipt(count):
                        raise ValueError
                self.result = data
        except (OSError, subprocess.SubprocessError):
            self.error = "Could not start the research CLI. Check the extracted files."
        except (ValueError, KeyError, TypeError, RecursionError):
            self.error = "Unexpected research CLI response. Check that the project files match."
        finally:
            self.process = None


class BrowserApp:
    def __init__(self, root):
        self.root = root
        root.title("Research browser")
        root.configure(bg=SURFACE)
        self.history = History()
        self.job = None
        self.poll_id = None
        self.find_entry = None
        self.address = tk.StringVar(root)
        self.actions = []
        self.links = []
        self.choice = self.delay = None
        self.original = self.preview = None
        self._style()
        scale = max(1, root.winfo_fpixels("1i") / 96)
        width = min(int(1180 * scale), int(root.winfo_screenwidth() * .94))
        height = min(int(780 * scale), int(root.winfo_screenheight() * .88))
        root.geometry(f"{width}x{height}")
        root.minsize(min(width, round(780 * scale)), min(height, round(540 * scale)))
        root.columnconfigure(0, weight=1)
        root.rowconfigure(2, weight=1)

        head = tk.Frame(root, bg=PAPER, padx=22, pady=14)
        head.grid(row=0, column=0, sticky="ew")
        head.columnconfigure(2, weight=1)
        self.label(head, "Research browser", 18, bold=True).grid(row=0, column=0, columnspan=3, sticky="w")
        self.clear_button = ttk.Button(head, text="Clear session", command=self.clear)
        self.clear_button.grid(row=0, column=3, columnspan=2, sticky="e")
        self.back = ttk.Button(head, text="←", width=3, command=lambda: self.move(-1))
        self.forward = ttk.Button(head, text="→", width=3, command=lambda: self.move(1))
        self.entry = ttk.Entry(head, textvariable=self.address, font=(self.family, 12))
        self.go = ttk.Button(head, style="Primary.TButton", text="Search", width=8, command=self.submit)
        self.stop = ttk.Button(head, text="Stop", width=5, command=self.cancel)
        for i, widget in enumerate((self.back, self.forward, self.entry, self.go, self.stop)):
            widget.grid(row=1, column=i, padx=(0 if not i else 7, 0), pady=(12, 0), sticky="nsew")
        self.progress = ttk.Progressbar(root, mode="indeterminate", style="Thin.Horizontal.TProgressbar")
        root.rowconfigure(1, minsize=3)
        self.body = tk.Frame(root, bg=SURFACE)
        self.body.grid(row=2, column=0, padx=20, pady=(14, 6), sticky="nsew")
        self.status = self.label(root, "", 10, color=MUTED, bg=SURFACE)
        self.status.grid(row=3, column=0, padx=22, pady=(1, 4), sticky="ew")
        privacy = ("Public information only. Mwmbl receives searches. Sites see your IP and requested address. "
                   "History stays in memory.")
        self.note = self.label(root, privacy, 9, color=MUTED, bg=SURFACE)
        self.note.grid(row=4, column=0, padx=22, pady=(0, 12), sticky="ew")
        for label in (self.status, self.note):
            label.configure(wraplength=max(100, width - 46))
            label.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(100, e.width - 2)))
        self.entry.bind("<Return>", lambda _: self.submit())
        root.bind("<Escape>", lambda _: self.cancel() if self.job else self.restore())
        root.bind("<Command-l>" if sys.platform == "darwin" else "<Control-l>", self.focus_address)
        root.bind("<Command-f>" if sys.platform == "darwin" else "<Control-f>", self.focus_find)
        root.bind("<Alt-Left>", lambda _: self.move(-1))
        root.bind("<Alt-Right>", lambda _: self.move(1))
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.address_trace = self.address.trace_add("write", self.sync)
        self.clear()

    def _style(self):
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        self.family = font.nametofont("TkDefaultFont").actual("family")
        style.configure(".", font=(self.family, 10), background=PAPER, foreground=INK)
        style.configure("TButton", padding=(9, 6), bordercolor=EDGE, lightcolor=PAPER, darkcolor=PAPER)
        style.map("TButton", background=[("disabled", SURFACE), ("active", "#e1f0ef")],
                  foreground=[("disabled", "#8796a6")])
        style.configure("Primary.TButton", font=(self.family, 10, "bold"), background=ACCENT,
                        foreground=PAPER, bordercolor=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT)
        style.map("Primary.TButton", background=[("disabled", "#d9e4e5"), ("active", "#005d57")],
                  foreground=[("disabled", MUTED)])
        style.configure("TEntry", padding=(10, 8), fieldbackground=SURFACE, bordercolor=EDGE)
        style.configure("TCombobox", padding=(7, 5), bordercolor=EDGE)
        style.map("TCombobox", fieldbackground=[("readonly", SURFACE)], foreground=[("disabled", MUTED)])
        style.configure("TNotebook", background=SURFACE, borderwidth=0)
        style.configure("TNotebook.Tab", padding=(12, 7), background=SURFACE)
        style.map("TNotebook.Tab", background=[("selected", PAPER)], foreground=[("selected", ACCENT)])
        style.configure("Thin.Horizontal.TProgressbar", background=ACCENT, thickness=3, troughcolor=SURFACE)

    def label(self, parent, text, size=10, *, bold=False, color=INK, bg=PAPER):
        return tk.Label(parent, text=text, font=(self.family, size, "bold" if bold else "normal"),
                        fg=color, bg=bg, anchor="w", justify="left", padx=0, pady=0)

    def message(self, text, error=False):
        self.status.configure(text=text, fg=ERROR if error else MUTED)

    def focus_address(self, event=None):
        self.entry.focus_set()
        self.entry.selection_range(0, "end")
        return "break"

    def focus_find(self, event=None):
        if self.find_entry and not self.job:
            self.tabs.select(0)
            self.find_entry.focus_set()
            self.find_entry.selection_range(0, "end")
        return "break"

    def sync(self, *_):
        busy = self.job is not None
        value = self.address.get().strip()
        current = self.history.current
        was_dirty = getattr(self, "dirty", False)
        self.dirty = bool(current and current.request.value != value)
        self.entry.configure(state="disabled" if busy else "normal")
        self.go.configure(text="Open" if value.lower().startswith("https://") else "Search")
        for button, active in ((self.back, self.history.can_move(-1)), (self.forward, self.history.can_move(1)),
                               (self.go, bool(value)), (self.clear_button, bool(value or current))):
            button.configure(state="normal" if active and not busy else "disabled")
        self.stop.configure(state="normal" if busy and not self.job.cancelled.is_set() else "disabled")
        enabled = not busy and not self.dirty
        for button, available in self.actions:
            button.configure(state="normal" if enabled and available else "disabled")
        if self.delay is not None:
            self.delay.configure(state="readonly" if enabled else "disabled")
            can_choose = enabled and len(self.choice["values"]) > 1
            self.choice.configure(state="readonly" if can_choose else "disabled")
        for text in self.links:
            text.tag_configure("link", foreground=ACCENT if enabled else MUTED)
        if self.dirty and not busy:
            self.message("Press Enter to submit. Escape restores the current address.")
        elif was_dirty and not busy:
            self.message("Ready")

    def reset_body(self):
        self.actions.clear()
        self.links.clear()
        self.find_entry = self.tabs = None
        self.choice = self.delay = None
        for child in self.body.winfo_children():
            child.destroy()
        self.original = self.preview = None

    def clear(self):
        if self.job:
            return
        self.history = History()
        self.reset_body()
        self.address.set("")
        panel = tk.Frame(self.body, bg=PAPER, highlightbackground=EDGE, highlightthickness=1)
        panel.pack(fill="both", expand=True)
        welcome = tk.Frame(panel, bg=PAPER)
        welcome.place(relx=.5, rely=.46, anchor="center")
        self.label(welcome, "PUBLIC RESEARCH", 10, bold=True, color=ACCENT).pack(anchor="w")
        self.label(welcome, "Search or open a page", 22, bold=True).pack(anchor="w", pady=(9, 10))
        self.label(welcome, "Enter public keywords to search Mwmbl, or paste an HTTPS address\n"
                   "to view a snapshot. Choose which results to open.", 11, color=MUTED).pack(anchor="w")
        try:
            research.check_installation("browser")
        except (research.ResearchError, ImportError, OSError):
            hint = "For page previews, run  python setup_browser.py  once."
        else:
            hint = "Browser installed. Each new page opens in a fresh virtual machine."
        self.label(welcome, hint, 10, color=MUTED).pack(anchor="w", pady=(22, 0))
        self.message("Ready")
        self.focus_address()

    def restore(self):
        current = self.history.current
        self.address.set(current.request.value if current else "")
        self.message("Ready")
        self.focus_address()

    def move(self, step):
        if not self.job and self.history.can_move(step):
            self.history.position += step
            self.render()
            self.message("Restored from this session. No new request was made.")

    def navigate(self, request):
        if self.job or self.dirty or request is None:
            return
        step = self.history.adjacent(request)
        if step is None:
            self.start(request)
        else:
            self.move(step)

    def reset_view(self):
        if self.job or self.dirty or not self.history.current:
            return
        step = self.history.original()
        if step is None:
            self.start(Request(self.history.current.request.value))
        else:
            self.move(step)

    def view(self, request):
        if self.delay is not None and request is not None:
            request = replace(request, wait=self.delay.current())
        self.navigate(request)

    def submit(self):
        if self.job:
            return
        try:
            self.start(Request.parse(self.address.get()))
        except ValueError as exc:
            self.message(str(exc), error=True)

    def start(self, request):
        if self.job:
            return
        self.job = CliJob(request)
        self.address.set(request.value)
        self.message("Opening a fresh snapshot…" if request.browsing else "Searching Mwmbl…")
        self.progress.grid(row=1, column=0, sticky="ew")
        self.progress.start(12)
        self.job.start()
        self.poll_id = self.root.after(60, self.poll)

    def cancel(self):
        if self.job:
            self.job.cancel()
            self.sync()
            self.message("Stopping…")

    def close(self):
        if self.job:
            self.job.cancel()
            self.job = None
        if self.poll_id is not None:
            self.root.after_cancel(self.poll_id)
            self.poll_id = None
        self.progress.stop()
        self.address.trace_remove("write", self.address_trace)
        self.address.set("")
        self.history = History()
        self.reset_body()
        self.root.destroy()

    def poll(self):
        job = self.job
        if job.is_alive():
            self.poll_id = self.root.after(60, self.poll)
            return
        self.poll_id = None
        self.job = None
        self.progress.stop()
        self.progress.grid_remove()
        self.sync()
        if job.cancelled.is_set():
            self.restore()
            self.message("Stopped")
        elif job.error:
            self.message(job.error, error=True)
            self.focus_address()
        else:
            self.show(job.request, job.result)

    def show(self, request, data):
        self.history.push(request, data)
        self.render()

    def render(self):
        visit = self.history.current
        request, data = visit.request, visit.data
        self.reset_body()
        self.address.set(request.value)
        self.entry.xview_moveto(0)
        if request.browsing:
            self.page(request, data, visit.pages)
        else:
            self.results(data)
        self.sync()

    def reader(self, parent):
        panel = tk.Frame(parent, bg=PAPER)
        panel.pack(expand=True, fill="both")
        text = tk.Text(panel, wrap="word", width=1, height=1, borderwidth=0, highlightthickness=0,
                       font=(self.family, 11), fg=INK, bg=PAPER, padx=18, pady=14, spacing2=3, spacing3=3,
                       selectbackground="#bce7e2", selectforeground=INK, exportselection=False)
        scroll = ttk.Scrollbar(panel, command=text.yview)
        scroll.pack(side="right", fill="y")
        text.configure(yscrollcommand=scroll.set)
        text.pack(fill="both", expand=True)
        text.tag_configure("heading", font=(self.family, 11, "bold"), spacing1=8)
        text.tag_configure("meta", font=(self.family, 9), foreground=MUTED)
        text.tag_configure("link", font=(self.family, 11, "bold"), underline=True, spacing1=8)
        text.tag_bind("link", "<Enter>", lambda _: text.configure(cursor="hand2" if not self.dirty and
                                                                   not self.job else "arrow"))
        text.tag_bind("link", "<Leave>", lambda _: text.configure(cursor="xterm"))
        return text

    def link_list(self, text, rows, search=False):
        self.links.append(text)

        def follow(url):
            if not self.job and not self.dirty and not text.tag_ranges("sel") and Request(url).browsing:
                self.navigate(Request(url))

        for index, item in enumerate(rows):
            url = item["source_url" if search else "url"]
            title = item["title" if search else "label"] or url
            tag = f"source{index}"
            text.insert("end", title, ("link", tag))
            text.tag_bind(tag, "<ButtonRelease-1>", lambda _, target=url: follow(target))
            if title != url:
                text.insert("end", "\n" + url, "meta")
            if item.get("snippet"):
                text.insert("end", "\n" + item["snippet"])
            text.insert("end", "\n\n")

    def results(self, data):
        rows = data["results"]
        heading = f"{len(rows)} search result{'s' if len(rows) != 1 else ''}"
        self.label(self.body, heading, 15, bold=True, bg=SURFACE).pack(anchor="w", pady=(0, 10))
        text = self.reader(self.body)
        if rows:
            self.link_list(text, rows, search=True)
        else:
            text.insert("end", "No matching sources. Try fewer or different keywords.\n\n")
        text.insert("end", "\n".join(data.get("limitations", ())), "meta")
        text.configure(state="disabled")
        self.message("Choose a title to open a snapshot." if rows else "Search complete")

    def action(self, parent, label, callback, enabled=True):
        button = ttk.Button(parent, text=label, command=callback)
        button.pack(side="left", padx=(6, 0))
        self.actions.append((button, enabled))
        return button

    def page_controls(self, request, page):
        """Only replay labels chosen from controls discovered in this snapshot."""
        bar = tk.Frame(self.body, bg=PAPER, padx=9, pady=6, highlightbackground=EDGE, highlightthickness=1)
        bar.pack(fill="x", pady=(0, 9))
        self.label(bar, "Page controls", bold=True).pack(side="left", padx=(0, 8))
        choices = page.get("controls", ())
        if len(request.reveal) >= CHOICE_LIMIT:
            choices = ()
            prompt = "Step limit reached"
        elif not choices:
            prompt = "No controls found"
        else:
            prompt = f"Choose a control ({len(choices)})"
        names = [f"{n}. {CONTROL_NAMES[item['kind']]}  ·  {item['label']}"
                 for n, item in enumerate(choices, 1)]
        choice = self.choice = ttk.Combobox(bar, width=1, height=10, state="readonly", values=[prompt, *names])
        choice.current(0)
        choice.pack(side="left", fill="both", expand=True)
        self.label(bar, "Extra wait", color=MUTED).pack(side="left", padx=(12, 6))
        delay = self.delay = ttk.Combobox(bar, width=4, state="readonly",
                                         values=[f"{i} s" for i in range(WAIT_LIMIT + 1)])
        delay.current(request.wait)
        delay.pack(side="left", fill="y")

        def open_view():
            if self.job or self.dirty:
                return
            index = choice.current()
            if index > 0:
                steps = (*request.reveal, choices[index - 1]["label"])
                self.view(replace(request, reveal=steps, focus=""))
            else:
                # An explicit reload always makes a fresh request, even after Back.
                self.start(replace(request, wait=delay.current()))

        def selected(_):
            if choice.current() > 0:
                apply.configure(text="Open choice", style="Primary.TButton")
                self.message(f"Step {len(request.reveal) + 1} of {CHOICE_LIMIT}. "
                             "Opening it contacts the site and repeats any previous choices.")
            else:
                apply.configure(text="Reload view", style="TButton")
                self.message("Reload this view with the chosen extra wait.")

        apply = self.action(bar, "Reload view", open_view)
        self.action(bar, "Reset view", self.reset_view, request != Request(request.value))
        choice.bind("<<ComboboxSelected>>", selected)
        return names

    def page(self, request, data, pages):
        page = data["page"]
        pdf = page.get("page_number") is not None
        html = page["content_type"] in ("text/html", "application/xhtml+xml")
        plain = research.plain_document(page["content_type"])
        bar = tk.Frame(self.body, bg=SURFACE)
        bar.pack(fill="x", pady=(0, 10))
        controls = tk.Frame(bar, bg=SURFACE)
        controls.pack(side="right")
        title = self.label(bar, page["title"] or page["source_url"], 14, bold=True, bg=SURFACE)
        title.configure(width=1)
        title.pack(fill="x")
        info = self.label(bar, page["source_url"], 9, color=MUTED, bg=SURFACE)
        info.configure(width=1)
        info.pack(fill="x")
        names = ()
        if html:
            self.action(controls, f"{page['expanded']} expanded" if request.expand else "Expand sections",
                        lambda: self.view(replace(request, expand=True)), not request.expand)
            names = self.page_controls(request, page)
        elif plain and (request.focus or request.scroll):
            self.action(controls, "Reset view", self.reset_view)
        previous, following = request.turn(page, -1), request.turn(page, 1)
        if pdf or previous or following:
            self.action(controls, "Previous", lambda: self.view(previous), previous is not None)
            self.action(controls, "Next page" if pdf else "Next view", lambda: self.view(following),
                        following is not None)

        panes = tk.Frame(self.body, bg=SURFACE)
        panes.pack(fill="both", expand=True)
        panes.rowconfigure(0, weight=1)
        panes.columnconfigure(0, weight=3, uniform="panes")
        panes.columnconfigure(1, weight=2, uniform="panes")
        left = tk.Frame(panes, bg=PAPER, highlightbackground=EDGE, highlightthickness=1)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        caption = (f"Page {page['page_number']} of {page['page_count']}" if pdf else
                   "First match" if page.get("focused") else
                   "Selected view" if request.reveal and not request.scroll else
                   f"View {request.scroll + 1}" if html or previous or following else "Snapshot")
        self.screenshot(left, caption, data.get("image"))

        tabs = self.tabs = ttk.Notebook(panes)
        tabs.grid(row=0, column=1, sticky="nsew")
        reading, sources, details = (tk.Frame(tabs, bg=PAPER) for _ in range(3))
        links = page.get("links", [])
        tabs.add(reading, text="Text")
        tabs.add(sources, text=f"Links ({len(links)})")
        tabs.add(details, text="Details")
        self.snapshot_text(reading, pages, request if html or plain else None)
        listing = self.reader(sources)
        self.link_list(listing, links)
        if not links:
            listing.insert("end", "No same-site links in this snapshot.")
        listing.configure(state="disabled")
        receipt = data.get("receipt", {})
        meta = self.reader(details)
        steps = "\n".join(f"{n}. {label}" for n, label in enumerate(page.get("applied", ()), 1))
        for label, value in (("Requested address", receipt.get("requested_url", request.value)),
                             ("Final address", page["source_url"]), ("Content type", page["content_type"]),
                             ("Page choices", steps or None),
                             ("Extra wait", f"{request.wait} s" if request.wait else None),
                             ("Requested phrase", request.focus or None),
                             ("Available page controls", "\n".join(names) if names else None),
                             ("Text length", f"{page['total_characters']:,} characters"),
                             ("Engine", receipt.get("engine")), ("Requests", receipt.get("requests")),
                             ("Bytes received", receipt.get("bytes_received")),
                             ("Resources declined or unavailable at the host", receipt.get("blocked_resources")),
                             ("Redirects", receipt.get("redirect_count")), ("Text SHA-256", page.get("text_sha256"))):
            if value is not None:
                meta.insert("end", label + "\n", "heading")
                meta.insert("end", str(value) + "\n")
        for limitation in data.get("limitations", ()):
            meta.insert("end", "\n" + limitation + "\n", "meta")
        meta.configure(state="disabled")
        if request.focus and not page.get("focused"):
            self.message("Could not locate that phrase in the rendered page. Check the Text tab.", error=True)
        elif request.reveal:
            self.message(f"{len(request.reveal)} of {CHOICE_LIMIT} steps used. "
                         "New views contact the site and replay your choices. See Details.")
        elif request.expand and not page["expanded"]:
            self.message("No additional sections were revealed.")
        else:
            self.message(f"{caption} loaded. You can read and find text locally. New views contact the site.")

    def snapshot_text(self, parent, pages, request=None):
        """Only the explicit screenshot action needs a new view. Find and paging stay local."""
        if not pages.text:
            text = self.reader(parent)
            text.insert("end", "This snapshot has no selectable text.")
            text.configure(state="disabled")
            return

        find_bar = tk.Frame(parent, bg=PAPER, padx=10, pady=8)
        find_bar.pack(fill="x")
        entry = self.find_entry = ttk.Entry(find_bar, width=1, exportselection=False)
        entry.insert(0, pages.query)
        entry.pack(side="left", fill="x", expand=True)
        ttk.Button(find_bar, text="Find next", width=-1, command=lambda: find()).pack(side="left", padx=(6, 0))
        entry.bind("<Return>", lambda _: find())
        if request is not None:
            def show_phrase():
                try:
                    self.view(request.show_phrase(entry.get()))
                except ValueError as exc:
                    self.message(str(exc), error=True)
                    entry.focus_set()

            self.action(find_bar, "Show in view", show_phrase).configure(width=-1)
        count = len(pages.starts)
        footer = tk.Frame(parent, bg=PAPER, padx=10, pady=7)
        footer.pack(side="bottom", fill="x")
        if count > 1:
            previous = ttk.Button(footer, text="Previous", width=-1, command=lambda: display(-1))
            following = ttk.Button(footer, text="Next", width=-1, command=lambda: display(1))
            previous.pack(side="left")
            following.pack(side="right")
        label = self.label(footer, "", 9, color=MUTED)
        label.pack(expand=True)
        text = self.reader(parent)
        text.tag_configure("found", background="#ffe596", foreground=INK)

        def display(step=0):
            if step:
                pages.turn(step)
            if count > 1:
                previous.configure(state="normal" if pages.index else "disabled")
                following.configure(state="normal" if pages.index + 1 < count else "disabled")
            label.configure(text=(f"Text {pages.index + 1} / {count}" if count > 1
                                  else f"{len(pages.text):,} characters"), fg=MUTED)
            text.configure(state="normal")
            text.delete("1.0", "end")
            text.insert("end", pages.part)
            text.configure(state="disabled")
            text.yview_moveto(0)
            if pages.match:
                start = pages.starts[pages.index]
                lo, hi = (f"1.0 + {pos - start} chars" for pos in pages.match.span())
                text.tag_add("found", lo, hi)
                text.see(lo)

        def find():
            query = entry.get()
            if len(query) > 512:
                label.configure(text="Try fewer words", fg=ERROR)
                return
            pages.find(query)
            display()
            if query and not pages.match:
                label.configure(text="No match", fg=ERROR)

        display()

    def screenshot(self, parent, caption, encoded):
        bar = tk.Frame(parent, bg=PAPER, padx=12, pady=5)
        bar.pack(fill="x")
        self.label(bar, caption, bold=True).pack(side="left")
        if encoded:
            try:
                self.original = tk.PhotoImage(master=parent, data=encoded, format="png")
            except tk.TclError:
                self.original = None
        if self.original is None:
            self.label(parent, "No preview available. See the Text tab.", color=MUTED).pack(expand=True)
            return
        area = tk.Frame(parent, bg=SURFACE)
        area.pack(expand=True, fill="both")
        area.columnconfigure(0, weight=1)
        area.rowconfigure(0, weight=1)
        canvas = tk.Canvas(area, width=1, height=1, bg="#e3e9f0", highlightthickness=0, yscrollincrement=22)
        canvas.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(area, command=canvas.yview)
        horizontal = ttk.Scrollbar(area, orient="horizontal", command=canvas.xview)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        canvas.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set)
        full_size = False
        factor = 0
        image = canvas.create_image(0, 0, anchor="nw")

        def redraw(event=None):
            nonlocal factor
            width, height = canvas.winfo_width(), canvas.winfo_height()
            if width < 2:
                return
            sample = 1 if full_size else (self.original.width() + width - 1) // width
            if sample != factor:
                self.preview = self.original if sample == 1 else self.original.subsample(sample)
                canvas.itemconfigure(image, image=self.preview)
                factor = sample
            w, h = self.preview.width(), self.preview.height()
            canvas.coords(image, max(0, (width - w) // 2), max(0, (height - h) // 2))
            canvas.configure(scrollregion=(0, 0, max(w, width), max(h, height)))

        def zoom():
            nonlocal full_size
            full_size = not full_size
            button.configure(text="Fit width" if full_size else "Actual size")
            redraw()

        button = self.action(bar, "Actual size", zoom)
        canvas.bind("<Configure>", redraw)
        canvas.bind("<MouseWheel>", lambda e: canvas.yview_scroll(-3 if e.delta > 0 else 3, "units"))
        if self.root.tk.call("tk", "windowingsystem") == "x11":
            canvas.bind("<Button-4>", lambda _: canvas.yview_scroll(-3, "units"))
            canvas.bind("<Button-5>", lambda _: canvas.yview_scroll(3, "units"))


def main():
    if not CLI.is_file() or not hasattr(research, "validate_browser_result") or not hasattr(research, "view_label"):
        print("The viewer needs the matching research.py. Extract the complete package.", file=sys.stderr)
        return 1
    if tk is None:
        print("The desktop viewer requires Python with Tk support. The CLI works without Tk.", file=sys.stderr)
        return 1
    if sys.platform == "win32":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    try:
        root = tk.Tk()
    except tk.TclError:
        print("The viewer needs a graphical desktop and a working Tk installation.", file=sys.stderr)
        return 1
    BrowserApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
