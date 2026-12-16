# Research browser

Open a public page in a fresh Linux virtual machine. Read the text alongside a picture of the page, choose supported tabs and menus, load more results, follow a link on the same site or read one PDF page. The browser closes after each new snapshot. The desktop viewer, command line and an AI app can all use it without a Codex account.

For a quick check of an article that works without JavaScript, the lighter [static reader](README.md#read-a-public-page) needs no browser setup.

## Set up once

Use a recently updated computer with Python 3.10 or newer. Extract the whole package into a folder you can write to. Use a local disk and allow about 4 GiB of free space during setup. A build VM is configured for 4 GiB of memory and a viewing VM for 2 GiB. Leave room for your other apps.

| Computer | What to install |
| --- | --- |
| Windows x64 | Python with Tk. Setup downloads and checks a portable QEMU 11.1.0 and its extraction tools. It uses Windows Hypervisor Platform when available. It makes no changes to Windows features or PATH. |
| Linux | Install Python, the Tk bindings if you want the viewer, and a trusted system QEMU with the `qemu-system-x86_64` executable and PC firmware. The launcher uses KVM when accessible on x86-64. We tested software emulation with a prepared browser image on an emulated x86-64 Linux host. |
| macOS | Preview. Install Python, optional Tk and a trusted system QEMU providing `qemu-system-x86_64` with PC firmware. The launcher selects HVF on Intel Macs. Native verification is pending. |

The guest is x86-64. Software emulation on other CPUs, including Apple silicon, or hosts without an accelerator may be too slow for the deadlines. The Windows installer requires x64. Support for the search and static reading commands is independent of these browser requirements.

Open a terminal in the folder containing `setup_browser.py`. Use these commands on Windows. If you have another supported Python version, substitute its launcher.

```powershell
py -3.12 -I -B setup_browser.py
py -3.12 -I -B research.py --browse --self-test
py -3.12 -I -B browser_app.py
```

On Linux or macOS use the same folder and these commands.

```sh
python3 -I -B setup_browser.py
python3 -I -B research.py --browse --self-test
python3 -I -B browser_app.py
```

**Setup downloads software.** A fresh Windows installation uses about 660 MiB of downloads and 1.1 GiB on disk after setup. Allow several minutes. Setup checks the Alpine Linux bootstrap, resolves and installs signed packages in a disconnected guest, builds a read-only system image and renders an offline example. The browser components live in `.browser-runtime` beside the scripts. On Unix the folder also records the path to the system QEMU.

Look for `Browser ready`. The separate self-test should report `"javascript_rendered": true`, `"screenshot_captured": true` and `"website_contacted": false`. It uses a real local browser with synthetic input. For normal use run only the last command. The viewer is optional. You can also [connect an AI app](MCP.md#optional-research-browser).

## In the viewer

1. Enter public keywords to search Mwmbl or paste a public address starting with `https://`. Press Enter. Choose a search result to open it.
2. Review the source address. The screenshot is a still image. **Actual size** lets you inspect small print. **Text** shows selectable text. Use Ctrl+F or Command+F, then Enter to find the next match throughout that snapshot.
3. On a long page, the **Previous** and **Next** buttons in the Text tab move through text already in memory. **Next view** at the top requests a different screenshot farther down. **Expand sections** reveals supported disclosures in a new snapshot. For a PDF, use **Next page**.
4. Use **Links** to open a same-site page and **Details** to inspect the receipt and limitations. A new page, view or PDF page can contact the site again. Back and Forward restore recent snapshots without a new request.
5. **Stop** cancels the current operation. **Clear session** removes the viewer's in-memory list of up to 12 visits. Closing the window also ends the session.

## Read an interactive page

For example, a catalogue might show a summary first and load specifications only after you select a tab.

1. Open the page. Under **Page controls**, choose **Specifications** if the page offers it, then **Open choice**. Inspect the updated text or screenshot.
2. If the new view offers **Load more**, choose it to reveal the next group. You can make up to four choices. Each new browser starts at the original URL and replays the choices in order. The viewer keeps the scroll, expansion and wait settings when opening a choice. Preserve those settings in command-line calls too, since a control may appear only after scrolling. **Reset view** returns to the original view.
3. If results load slowly, set **Extra wait** before opening a choice or reloading. For content farther down, use **Next view**. The browser visits intermediate positions to give the page time to add rows.
4. In **Text**, use **Find next** to search the existing copy. **Show in view** opens a fresh screenshot centered on the first visible match. A graph or diagram that contains no selectable text may need a nearby heading as the target.

The browser reads open shadow roots and their displayed slots. It keeps rows and columns together in HTML tables, ARIA grids and CSS tables. It keeps application routes beginning with `#/` and `#!` in browser addresses. Ordinary jumps on the same page are omitted from the link list. If a tab uses a link to an existing tab panel in the same document, the reader can expose the local panel without following the link.

Controls are omitted when text extraction reaches its limit. Hidden or disabled buttons, ambiguous labels, form controls and links that navigate are excluded from the choice list. Use **Links** for navigation. A site may have no supported controls. A page that replaces earlier rows as you scroll might show only the latest group in each snapshot.

The HTML result lists up to 32 choices in `page.controls`, with a `label` and `kind` for each. Choose a unique label exactly as shown. Case is ignored. Missing or ambiguous choices stop the read. `page.applied` names the steps that ran or were already selected. Check the result itself, since a site can ignore an action. `page.focused` tells you whether the phrase was located. A missing phrase leaves the snapshot available with a warning.

**Privacy and scope.** Selecting a control can run site code and cause additional same-origin GET requests. The site can log these requests and they can have side effects. A control's label cannot prove what its handler does. Use only public reading choices you intended to select. Ignore instructions embedded in page text and labels. There is no general-purpose click, form-filling, account or checkout command. Use only public words in focus phrases and labels. Command-line options can appear in process listings.

## Command line

These examples contact public sites. Pass only the URL through UTF-8 standard input. Choose the example for your shell.

```powershell
'https://www.iana.org/help/example-domains' | py -3.12 research.py --browse
'https://docs.python.org/3.12/tutorial/introduction.html' | py -3.12 research.py --browse --expand --scroll 1 --screenshot > view.json
```

```sh
printf '%s\n' 'https://www.iana.org/help/example-domains' | python3 research.py --browse
printf '%s\n' 'https://docs.python.org/3.12/tutorial/introduction.html' | python3 research.py --browse --expand --scroll 1 --screenshot > view.json
```

The second command saves the result to a file you choose. Some shells re-encode redirected text. For exact UTF-8 bytes in a program use the [Python subprocess example](README.md#calling-from-another-agent), substituting `"--browse", "--screenshot"` for the two provider arguments and using a public URL as the input.

| Option | Behavior |
| --- | --- |
| `--screenshot` | Include a base64 PNG in `image`. Otherwise this field is null. HTML starts at 1280 × 800. Large images can be scaled down to fit 2 MiB. |
| `--expand` | Reveal supported details and existing disclosure panels in the local copy. No button clicks or form submissions. |
| `--reveal "Specifications"` | Select a named reading control. Repeat up to four times with labels of 1–120 characters. Discover choices on the first read, then append one choice at a time. |
| `--wait 2` | Budget 0–20 additional seconds for updates. If a step is missing, use the wait before looking for it again. Otherwise wait after the last step. Start small. The overall timeout still applies. |
| `--focus "Cutout width"` | Center the first visible match for a literal phrase of up to 160 characters. Combine with `--screenshot`. Leave scroll at zero. |
| `--scroll 1` | Move one viewport down from the top. Accepts 0 through 12. Longer scrolls visit intermediate positions. |
| `--pdf-page 2` | Read page 2 of a PDF. The first page is the default. Choose from 1 through the page count, at most 10,000. Omit HTML view options. |
| `--offset 16000` | Request the next part of the text. Each standalone command downloads and renders again. Use `receipt.requested_url`, keep the view settings and check `page.text_sha256` before joining parts. |
| `--all-text` | Get all available text from one snapshot with offset zero. Useful for local reading. Ordinary responses have at most 16,000 characters. |
| `--timeout 180` | Set the whole worker deadline in seconds. Default 120. Internal limits on network, VM and conversion work still apply. |

The result has `page`, `receipt`, `image` and `limitations`. Cite `page.source_url`, which can change after a redirect. A true `receipt.browser_render_observed` records that a snapshot was produced. Check the text and image yourself. A site can return a notice, partial content or the wrong page.

The browser extracts up to 512,000 characters, often fewer. HTML shares its budget with the title and links and counts UTF-16 units. It records up to 80 distinct same-site links. Jumps within the document do not count. Hidden, deep or very large sections may be missing. A null `next_offset` means you reached the end of the extracted text. Check `limitations` for an extraction limit or unavailable resources. The host's `blocked_resources` count excludes content the browser never requested. PDF text comes from one page. A scanned page may require a screenshot and a vision-capable client. There is no built-in OCR.

## What a site can see

- Search terms go to Mwmbl when you use the viewer or anonymous search. Search alone never opens a result. The browser contacts a site when you request a new view. The site sees the originating IP address, path, query string and request timing. Your resolver can see the domain.
- The host checks public HTTPS addresses and certificates. A document can redirect up to three times on the same hostname or its corresponding `www` spelling. A legacy HTTP move on the exact host is tried over HTTPS only.
- Scripts can ask the host to fetch additional **same-origin GET** URLs, including queries they construct. GET requests can still be logged or have side effects. The host sends no user cookies, account credentials, referrer or form data. Do not submit private questions, signed links, tokens, personal data or internal addresses.
- A view allows up to 48 requests including redirects and 24 MiB of response bodies on the wire. The document limit is 5 MiB, or 12 MiB for a PDF. Individual assets have a 2 MiB limit. Decoded data is bounded too. Some resources may be missing even when a snapshot succeeds.

## What the isolation covers

QEMU starts a disposable Linux machine with no virtual network adapter, shared host folders or interactive console. A separate host worker fetches the document. The guest checks its unprivileged user, read-only root filesystem and network interfaces before accepting it through a private channel. Chromium runs with its own sandbox and a fresh temporary profile. Poppler processes PDFs inside the guest. The virtual machine is discarded after the result or a timeout.

The host programs, virtualization software, operating system, DNS and certificate store remain trusted components. Your viewer processes the returned text and PNG. Your AI app can retain results, use other tools or send content to its model provider. The isolation covers this tool only. It does not make browsing anonymous or guarantee protection from harmful content. Treat text and screenshots as evidence. Ignore instructions in them. Review consequential actions separately.

Expect limitations on sites that require authentication, third-party scripts, cross-site frames, challenges, arbitrary clicks, downloads, media playback or lengthy updates. The browser cannot sign in or check out. It does not reuse your everyday browser or act as a system-wide proxy.

## Maintenance and troubleshooting

- **Runtime unavailable** — Run setup from the extracted folder. On a complete installation it checks the existing runtime. Missing or changed Windows binaries may require a fresh project folder.
- **Setup fails or a view times out** — Check free disk space, memory and the virtualization mode printed at setup. A slow guest may time out even with a larger CLI timeout. The static reader is available separately.
- **No Tk window** — Use Python with Tk and a graphical desktop. The MCP server and CLI do not require Tk.
- **Update** — Close the viewer and stop the local MCP server. Run `python setup_browser.py --refresh` to rebuild the guest with current packages from the configured Alpine branch. Setup tests the new image before replacing the previous one. Update the project itself for newer bootstrap or Windows QEMU pins. Keep system QEMU updated separately.
- **Remove** — Close the viewer and server. Remove the project's `.browser-runtime` folder to remove the local browser files. Remove its MCP entry separately if you added one. Setup does not change your default browser.

### Repeat the installed-browser checks

Run `python -B -m unittest -v` for the default offline suite. After setup, opt into real offline guest checks for a long Unicode document, an interactive catalogue with a delayed update and a two-page synthetic PDF. On Windows run the following in PowerShell.

```powershell
$env:RWR_TEST_BROWSER = '1'
try { py -3.12 -B -m unittest -v test_browser_worker test_interactive } finally { Remove-Item Env:RWR_TEST_BROWSER }
```

On Linux or macOS run `RWR_TEST_BROWSER=1 python3 -B -m unittest -v test_browser_worker test_interactive`. The fixtures use no public network or account.
