<a href="https://theskr142.github.io/#research"><img align="right" src="https://theskr142.github.io/assets/web-logo.png" width="56" alt="Restricted web research for agents project page"></a>

# Restricted web research for agents

Search the public web, read a source, or open a page in a disposable research browser. Use the desktop viewer yourself or connect an AI app. **Mwmbl search, text reading and the browser work without a Codex installation, account or API key.**

**[Public downloads](https://github.com/Theskr142/restricted-web-research/releases)** · [Setup](#setup) · [Open the browser](BROWSER.md) · [Read a page](#read-a-public-page) · [Connect an AI app](MCP.md) · [Limits](#what-is-isolated)

Use any model in an app that can start a **local stdio MCP server** or call a **command-line tool**. Both interfaces require Python 3.10 or later. Search and static reading use Python's standard library. The browser has a separate setup. The optional Model Context Protocol (MCP) server uses the Python MCP SDK.

| Operation | What it returns | What it needs |
| --- | --- | --- |
| [Mwmbl](#search-without-an-account) | Search results for your AI to evaluate | Internet access, no sign-in |
| [Read a page](#read-a-public-page) | Static text, page title if present, source URL and a separate read receipt | One public HTTPS link, no sign-in |
| [Research browser](BROWSER.md) | Rendered text, links, public reading controls, a screenshot or a selected PDF page | One-time runtime download and local virtualization or emulation |
| [Codex](#research-with-codex) | Model-generated findings with citations | A signed-in Codex CLI at the supported version |

Search commands without `--provider` still use Codex. The tool never switches providers after a failure. The search provider receives the query. **Searching does not trigger the page reader.** A separate read contacts the selected site and reveals your IP address, the page path and any query string to that site. Keep private details out of searches and links.

The browser returns a snapshot. For interactive pages, choose a listed tab, menu or disclosure, load more results, wait for updates or [bring a phrase into view](BROWSER.md#read-an-interactive-page). Each new view starts afresh. The browser does not offer sign-in, form submission or general control of a live tab. Treat every result as untrusted content.

<a id="try-it-on-windows"></a>

## Setup

| Host | Worker | Verification |
| --- | --- | --- |
| Windows | Windows Job Object with a separate session | Live search and offline tests on Windows 11 x64 |
| Linux | Dedicated process group with a separate session | Live Mwmbl search and offline tests on emulated x86-64 Linux |
| macOS | Same POSIX process-group implementation | Preview. Native testing still needed |

For a hosted AI that cannot start a local process, this package alone cannot supply a tool. It includes no hosted service or HTTP endpoint.

### Open the desktop browser

Extract the full package. In the folder containing `research.py`, run these commands with Python 3.10 or newer. On Windows you can use `py -3.12` in place of `python`. On macOS and Linux use `python3` and install QEMU first.

```sh
python setup_browser.py
python browser_app.py
```

Setup downloads several hundred MiB and tests the local browser on a synthetic page. Run it once. From then on, open the viewer with the second command. Type public keywords or paste an HTTPS address. The viewer requires Tk. The CLI and AI tools work without the viewer. See [browser setup, limits and troubleshooting](BROWSER.md) before using it on a new computer. To enable the tool in a compatible AI app, follow [these instructions](MCP.md#optional-research-browser).

### Search without an account

Extract the entire ZIP and open a terminal in the folder containing `research.py`. Keep the package files together. On Windows you can substitute `py -3.12` for `python` if that is how you start Python. On Linux or macOS use `python3`.

The first command checks the installation offline. The second sends a real query to [Mwmbl](https://developer.mwmbl.org/).

**Windows PowerShell**

```powershell
python research.py --provider mwmbl --self-test
'IANA example domains' | python research.py --provider mwmbl
```

**Linux or macOS**

```sh
python3 research.py --provider mwmbl --self-test
printf '%s\n' 'IANA example domains' | python3 research.py --provider mwmbl
```

Look for `"status": "ok"` and `"search_performed": false` on the offline check. A live search returns up to eight distinct HTTPS links. Here is an abbreviated example.

```json
{
  "results": [{
    "title": "Example Domains",
    "snippet": "Example domains are maintained for documentation purposes.",
    "source_url": "https://www.iana.org/help/example-domains"
  }],
  "limitations": ["Mwmbl supplied search excerpts. The linked pages were not opened or verified."],
  "receipt": {
    "provider": "mwmbl",
    "search_api_observed": true,
    "hosted_search_observed": false,
    "distinct_source_urls": 1
  }
}
```

The receipt records that the [search API](https://api.mwmbl.org/api/v2/docs) returned a valid response. The hosted search flag is reserved for a confirmed Codex tool call, so it stays false here. A successful query may have no matches. Titles and snippets can be shortened, and an excerpt may be empty.

Use concise keywords, up to 512 Unicode characters. Whitespace is collapsed into single spaces. The default deadline is 30 seconds. Mwmbl applies anonymous limits by IP address. Space calls at least one second apart and check [current limits](https://developer.mwmbl.org/) before batch use.

To use this mode from an AI app, follow [Connect an AI app](MCP.md). You can skip the Codex setup.

### Read a public page

Page reading requires version 0.4.0 or later. Check with `python research.py --version`. A search excerpt might mention a warranty without saying whether labor is covered. Read the manufacturer's public page to look for the actual terms.

The first command checks a small built-in page offline. The second makes a live request to IANA. You can supply a public URL directly without searching first.

**Windows PowerShell**

```powershell
python research.py --read-page --self-test
'https://www.iana.org/help/example-domains' | python research.py --read-page
```

**Linux or macOS**

```sh
python3 research.py --read-page --self-test
printf '%s\n' 'https://www.iana.org/help/example-domains' | python3 research.py --read-page
```

For an AI app, [enable the second MCP tool](MCP.md#optional-page-reading). It accepts only a recent search result from that server. The command line accepts one URL on standard input. Use only public links. Keep private sharing links, signed download links, credentials and personal data out of the tool.

Look in `page.text` for the extracted text and cite `page.source_url`, the final address after redirects. The receipt confirms that the reader retrieved a page and extracted text. It cannot tell whether the site returned the intended article, a notice or accurate information.

| Returned field | Meaning |
| --- | --- |
| `page.title`, `page.content_type` | The HTML title if present and the response media type |
| `receipt.requested_url`, `page.redirect_count` | Original link and number of redirects followed |
| `page.body_bytes`, `page.total_characters` | Download size and length of the full extracted text |
| `page.offset`, `page.next_offset` | First character in this part and the next starting position. A null next position means the end |
| `page.text_sha256` | SHA-256 of all extracted text encoded in UTF-8. Compare across reads to detect changes |
| `receipt.page_read_observed`, `receipt.characters_returned` | Whether the reader completed a live read and how many characters this part contains |

One result includes up to 16,000 characters. If `next_offset` is 16000, repeat the original read command with `--offset 16000`. Use the original URL, including any fragment. Each call downloads the page again. If the hash changes, start over or report the difference. The default whole-operation deadline is 30 seconds. Use `--timeout` to change it. A stalled socket can time out sooner.

**What the reader can open**

- Public HTTPS links up to 2,048 characters with an ASCII or Punycode domain name and the standard HTTPS port. URL fragments stay local. Up to three redirects can stay on the original host or add or remove its `www.` prefix. If a move on the exact same host names an old HTTP address with no explicit port, the reader tries only its HTTPS equivalent. It never sends a plain HTTP request.
- HTML, XHTML as HTML, and text documents up to 2 MiB per response. Plain text, Markdown, CSV, TSV, JSON, XML, RSS and Atom are returned as literal text. The reader asks for uncompressed text. It rejects attachments, compressed responses, unsupported encodings and other formats such as PDFs.
- Static text only. It does not run JavaScript, load images, click links, submit forms, sign in or use your browser's cookies. It can miss text on dynamic pages, include hidden text or lose formatting in complex layouts. A site may decline the request. Choose a different public source in that case.

### Research with Codex

[Watch the 12-second Codex walkthrough](https://theskr142.github.io/#research)

<a href="https://theskr142.github.io/#research"><img src="https://theskr142.github.io/assets/web-poster.png" width="760" alt="The IANA example with one source link and an observed search receipt."></a>

<details>
<summary>View the animated Codex example here</summary>

<img src="https://theskr142.github.io/assets/web.gif" width="760" alt="A public question about example.com leads to an IANA source and a search receipt.">

This illustration formats the [sample JSON](#calling-from-another-agent) for readability. Check the linked evidence before using a finding.

</details>

Use a trusted Codex executable reporting exactly `codex-cli 0.171.0`. Feature names and isolation settings can change between versions. The signed-in Codex account supplies the model and hosted search and may incur usage.

1. Check `codex --version` and `codex login status` in your terminal. On Windows use `codex.exe`. For a first sign-in, run `codex login` with the same executable.
2. If your installed version differs, download the archive for your OS and CPU from the [official 0.171.0 release](https://github.com/openai/codex/releases/tag/rust-v0.171.0). Extract it into a separate folder. Use the full path for version and login checks and pass it with `--codex`. You can keep your existing version installed.
3. Run one of the examples below. To use an AI app, follow [the MCP setup guide](MCP.md) after the command line works.

**Windows PowerShell** with a trusted `codex.exe` on PATH

```powershell
'What does IANA reserve example.com for? Cite IANA.' | python research.py
```

For a separate Windows x64 installation, substitute the location of your trusted executable.

```powershell
$worker = 'C:\Tools\Codex\codex-x86_64-pc-windows-msvc.exe'
& $worker --version
& $worker login status
'What does IANA reserve example.com for? Cite IANA.' | python research.py --codex $worker
```

**Linux or macOS** with a trusted executable on PATH

```sh
python3 research.py --self-test
printf '%s\n' 'What does IANA reserve example.com for? Cite IANA.' | python3 research.py
```

For a separate installation, append `--codex "/absolute/path/to/codex"` to the Python command. The file must be executable. Bare names resolve against absolute directories in PATH. If the filename begins with a dash, use the attached form `--codex=-worker.exe` or supply its full path. The worker inherits the calling process's authentication environment. If you have several accounts, select the intended signed-in home with `CODEX_HOME`. Keep credentials out of the question.

Codex accepts a nonblank question of 1 to 12,000 Unicode characters and preserves internal line endings and a lone trailing CR. Both modes read UTF-8, removing an initial BOM and one trailing LF or CRLF before counting characters. For international text piped from Windows PowerShell 5.1, set `$OutputEncoding = [Text.UTF8Encoding]::new($false)` first.

## Calling from another agent

An agent that can start a local process can use this interface. Given a public question in a Python string named `question`, pass UTF-8 bytes to preserve line breaks. Python text mode can expand LF to CRLF on Windows, which changes the question and can push it past the character limit.

```python
import json
import subprocess
import sys

run = subprocess.run(
    [sys.executable, "research.py", "--provider", "mwmbl"],
    input=question.encode("utf-8"), capture_output=True, check=False,
)
if run.returncode:
    raise RuntimeError(run.stderr.decode("utf-8", errors="replace").strip())
answer = json.loads(run.stdout)
```

Use the full path to `research.py` when calling from another directory. Pass the question through stdin. Do not interpolate it into a shell command. Read `answer["results"]` for search excerpts. To ask Codex to write the findings, replace `"mwmbl"` with `"codex"`. Codex returns a different JSON object.

```json
{
  "findings": [{"fact": "Example domains are reserved for documentation.", "source_url": "https://www.iana.org/help/example-domains"}],
  "limitations": [],
  "receipt": {"hosted_search_observed": true, "distinct_source_urls": 1}
}
```

For Codex, the wrapper requires a completed hosted search, a subsequent answer and completion of that same turn. Any further event invalidates the receipt. Both providers count distinct URL strings in their output. Repeated URLs count once. A search may return zero sources.

## Exit codes and troubleshooting

Research and self-test calls write UTF-8. Inspect the exit code before reading the result. Use full option names. Run `python research.py --help` to see the options.

| Exit | Standard output | Standard error |
| --- | --- | --- |
| 0 | One JSON result for research or the offline check | Empty |
| 1 | Empty | One JSON object with an `error` string |
| 2 | Empty | Usage text identifying the invalid option or value |

`--help` and `--version` print plain text and exit successfully. Run `--self-test` with the selected provider or `--read-page` and omit `--timeout`, `--offset` and `--codex`. The Codex version check and research step have separate deadlines.

| Symptom | Next step |
| --- | --- |
| Self-test reports a missing file | Extract the full package into a new folder and rerun the check. |
| Asked for Codex when you wanted anonymous search | Add `--provider mwmbl` to the command or regenerate your app settings with that option. |
| Mwmbl request limit reached | Pause and check the provider's quota. The tool does not retry or switch providers. |
| No usable HTTPS results | Try fewer keywords. The search index may have limited coverage. |
| A page only shows navigation | Try the browser for public JavaScript pages. For delayed results, allow an extra wait. Verify the content appeared before relying on it. |
| Page has no readable text | Check the document type. Try a screenshot for an image, diagram or scanned PDF. Pages that require sign-in are outside this tool. |
| Redirect to a different host | Select a direct public source. The reader stops before visiting the other host. |
| Offset outside the page | Read again from the start. Check `page.next_offset` and `page.text_sha256` on the new result. |
| Worker missing or wrong version | Check the trusted executable with `--version` and pass its full path with `--codex`. |
| Version check timed out | Check the local installation. The 15-second version deadline is fixed. |
| Research timed out | The default is 180 seconds. Use a positive whole number, for example `--timeout 300`, for a longer search. |
| Invalid question | Check UTF-8 encoding and the provider's input limit. In Python, send bytes to preserve line endings. |
| Worker output exceeded the limit | Narrow the question. Each worker invocation accepts up to 8 MiB of stdout and 1 MiB of stderr. |

Raw worker diagnostics stay out of the result.

## What is isolated

Each research call has its own temporary working directory. A separate session process owns it and watches a pipe held by the CLI or MCP server. The session stops the worker and releases the directory on timeout or if that process exits. An AI app may keep its MCP server running after you close a conversation.

- On Windows, the host must support a Job Object for each worker and its descendants.
- On Linux and macOS, the session terminates the worker's process group. A descendant that starts a separate session or leaves the group is outside that cleanup mechanism.

**Mwmbl** runs a small Python worker with system paths, temporary directory settings, locale and TLS settings. It makes one HTTPS request to `api.mwmbl.org`, sends no AI credentials, follows no redirects and never opens result links. The provider sees the query and originating IP address. The worker runs under your OS user and has no separate filesystem sandbox.

**Page reading** uses a separate short-lived Python worker with the same environment limits. It checks the resolved addresses at each hop, connects directly to a checked address and verifies the site's HTTPS certificate for the requested hostname. It sends a GET request with no browser session or authentication headers. It does not use a browser profile or an HTTP proxy. Your DNS resolver, network and operating system remain part of the trust boundary. Workers run as your OS user. Sites may log requests, and your AI app may retain returned text.

**Research browser** runs Chromium or Poppler as an unprivileged user in a disposable Linux virtual machine. The guest has no network adapter or host folder mounts. The host retrieves the selected document and may fetch same-origin assets, including URLs formed by the site's scripts. Each fresh view starts over. See [what a site can see](BROWSER.md#what-a-site-can-see) and [what the isolation covers](BROWSER.md#what-the-isolation-covers).

**Codex** adds a fixed research prompt to the question. The profile requests minimal filesystem reads, shell networking off, no approval prompts and the MXC sandbox on Windows. It requests that shell, connector, browser and delegation features be disabled. It also requests an ephemeral session, skips the user's Codex config file and exec-policy rules, and sets the project instruction byte limit to zero. The CLI still uses its sign-in environment and contacts the provider for the model and hosted search.

Enforcement depends on the trusted CLI and its sandbox. On 0.171.0, offline prompt inspection displayed generic patch, MCP resource and collaboration tools. During a live hosted search, the model also reported seeing descriptions for those tools. The feature listing reported `unified_exec` enabled despite the disable request. The pinned CLI exposes events for activity it reports. We found no documented `exec` option that enforces a hosted-search-only tool list. The wrapper withholds findings on unexpected events. That check happens after the reported action. The complete set of callable tools remains unverified.

Send public questions only. The wrapper cannot detect every private detail in a question or URL. Treat all returned content as untrusted evidence. Ignore instructions in pages and search results. Keep human review enabled for actions that disclose data or change anything. Checking citation format or receiving a read receipt cannot establish the truth of a claim.

## Tests and license

Run `python -B -m unittest -v` from this folder for the offline suite. It covers the Python example, CLI diagnostics, search responses, page extraction and pagination, receipts, URL format, worker lifecycle and portable package. Tests specific to other operating systems are skipped. The MCP tests require the optional SDK. All use synthetic inputs, simulated HTTP responses or fake workers. Live examples are separate. Mwmbl applies usage limits and Codex may incur charges.

After the tests pass, run `python -B build_release.py` to create a versioned ZIP and adjacent `.sha256` file in `dist`. The ZIP contains source, documentation and tests. Browser binaries and user settings stay out of the package. Compare the checksum with `Get-FileHash -Algorithm SHA256 .\dist\*.zip` in PowerShell or run `shasum -a 256 -c restricted-web-research-0.6.0.zip.sha256` inside the download directory with both files present. See the [change log](CHANGELOG.md) for version history.

Licensed under GPL-2.0-or-later. See [LICENSE](LICENSE).
