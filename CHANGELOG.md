# Change log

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
