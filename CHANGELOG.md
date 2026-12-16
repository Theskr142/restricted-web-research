# Change log

## 0.6.0

- Choose up to four named reading steps in a fresh browser view. Supported controls include tabs, menus, accordions, more results and some pagers. The [viewer and command line](BROWSER.md#read-an-interactive-page) and [optional AI adapter](MCP.md#optional-research-browser) expose these choices.
- Read rendered content inside open web components, follow supported hash routes, scroll through lazy content, wait for delayed updates and center a phrase for a screenshot.
- Read Markdown, JSON, CSV, TSV, XML and common feed types as literal text. Chromium also accepts GIF and AVIF documents and inline data images.
- Replaying steps can run page handlers and cause further same-origin requests. Review the result. The passive expansion option continues to reveal existing panels without clicking buttons.

## 0.5.0

- Open public HTTPS pages in the optional [desktop research browser](BROWSER.md) or with `research.py --browse`. Read rendered text, inspect a screenshot, reveal supported sections, follow same-site links or open a selected PDF page.
- Run `setup_browser.py` once to assemble and test the local runtime. Each new view uses a fresh, disconnected Linux virtual machine. The host fetches the document and permitted same-origin assets. The site can see your IP address and requested URLs.
- Enable [`browse_public_page`](MCP.md#optional-research-browser) with `--enable-browser` in a local MCP client. Existing search and static reading settings stay unchanged.
- Use `--all-text` for a complete bounded snapshot. The viewer searches that text locally. The AI tool can serve subsequent parts from the same snapshot for up to two minutes without another site request.
- The browser is optional. Anonymous search and static page reading continue to work without it.

## 0.4.0

- Read the static text of a selected public HTTPS page with `--read-page`. This works without a search, browser profile, Codex account or API key.
- Add `--enable-page-read` to the MCP server to let an AI read a recent search result. Existing configurations still expose only the search tool. The destination site sees the request and IP address.
- Page results include the final source, title when present, text, continuation offset, text checksum and a separate read receipt. Each read fetches the page again.
- The reader accepts HTML and plain text within [documented limits](README.md#read-a-public-page). It does not run scripts or submit forms. Treat returned content as untrusted.
- Added offline page extraction, transfer, CLI, packaging and MCP integration tests. Use `python research.py --read-page --self-test` to check the installation offline.

## 0.3.0

- Choose `--provider mwmbl` for [web search without a Codex account or API key](README.md#search-without-an-account). Both the CLI and the local MCP server support it. Your AI can write an answer from up to eight HTTPS results.
- Mwmbl returns titles and search excerpts in `results` with a provider-specific receipt. The worker sends one query to the search API and never opens result links.
- Existing commands and MCP settings still use Codex unless you select Mwmbl. There is no automatic fallback between providers.
- The Mwmbl offline self-test requires only Python. Tests cover query encoding, response limits, timeouts, provider errors, duplicate URLs, receipts and generated MCP settings.

## 0.2.0

This release keeps the research JSON format and the pinned `codex-cli 0.171.0` requirement.

- A local stdio MCP adapter gives compatible AI apps one public research tool. The optional configuration command prints the paths for the current machine.
- The same ZIP includes the Windows worker and a process-group implementation for Linux and macOS. See the [platform verification table](README.md#setup) for test coverage.
- The Python caller example sends UTF-8 bytes, preserving multiline questions at the character limit.
- Executable names starting with a dash survive the second command-line parse. Invalid options produce usage text, including `--worker`, and redirected diagnostics use UTF-8.
- `--version` identifies the wrapper. `--self-test` checks the local files and worker without calling Codex.
- Timeout errors identify the failed step. Responses containing incomplete Unicode characters are rejected before returning findings.
- The portable ZIP includes source, tests, documentation and license. The build produces a SHA-256 file alongside the ZIP.

## 0.1.0

Initial Windows release with a separate Codex worker, JSON results, search receipts, citation validation, worker deadlines and offline tests.
