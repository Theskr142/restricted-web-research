<a href="https://theskr142.github.io/#research"><img align="right" src="https://theskr142.github.io/assets/web-logo.png" width="56" alt="Restricted web research for agents project page"></a>

# Restricted web research for agents

Give an AI app a way to research a public question and return findings, HTTPS sources, limitations and a search receipt. A separate Codex CLI worker runs the search. The wrapper adds a fixed prompt to the question and leaves the caller's other conversations and files out of that prompt.

**[Download the portable ZIP](https://github.com/Theskr142/restricted-web-research/releases/download/v0.2.0/restricted-web-research-0.2.0.zip)** · [Setup](#setup) · [Connect an AI app](MCP.md) · [Limits](#what-is-isolated)

Choose the **command line** for scripts or the optional **Model Context Protocol (MCP)** server for apps that support local stdio tools. The calling AI can use another model. Both interfaces require Python 3.10 or later and use a signed-in Codex CLI for live searches. The command line uses only the Python standard library.

This tool handles public research. It does not provide interactive browser tabs, website logins, form submission or a guarantee that returned content is safe. The search provider receives the question. Review what your AI app sends and check the cited sources.

[Watch the 12-second walkthrough](https://theskr142.github.io/#research)

<a href="https://theskr142.github.io/#research"><img src="https://theskr142.github.io/assets/web-poster.png" width="760" alt="The IANA example with one source link and an observed search receipt."></a>

<details>
<summary>View the animated example here</summary>

<img src="https://theskr142.github.io/assets/web.gif" width="760" alt="A public question about example.com leads to an IANA source and a search receipt.">

This illustration formats the [sample JSON](#calling-from-another-agent) for readability. Check the linked evidence before using a finding.

</details>

<a id="try-it-on-windows"></a>

## Setup

| Host | Worker | Verification |
| --- | --- | --- |
| Windows | Windows Job Object with a separate session | Live search and offline tests on Windows 11 x64 |
| Linux | Dedicated process group with a separate session | Offline checks with a simulated worker on emulated x86-64 Linux |
| macOS | Same POSIX process-group implementation | Preview. Native testing still needed |

For a hosted AI that cannot start a local process, this package alone cannot supply a tool. It includes no hosted service or HTTP endpoint.

### Check the installation offline

Extract the entire ZIP and open a terminal in the folder containing `research.py`. Keep the package files together. On Windows you can substitute `py -3.12` for `python` if that is how you start Python. On Linux or macOS use `python3`.

```powershell
python --version
python research.py --version
python research.py --self-test
```

Look for `"status": "ok"` and `"search_performed": false`. The self-test checks the bundled files, a temporary working directory and a round trip through a local Python worker. It does not run Codex, require sign-in or make a search.

### Set up live research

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

Send a nonblank question of 1 to 12,000 Unicode characters as UTF-8. The wrapper removes an initial UTF-8 BOM and one trailing LF or CRLF before counting characters. It preserves internal line endings and a lone trailing CR. For international text piped from Windows PowerShell 5.1, set `$OutputEncoding = [Text.UTF8Encoding]::new($false)` first.

## Calling from another agent

An agent that can start a local process can use this interface. Given a public question in a Python string named `question`, pass UTF-8 bytes to preserve line breaks. Python text mode can expand LF to CRLF on Windows, which changes the question and can push it past the character limit.

```python
import json
import subprocess
import sys

run = subprocess.run(
    [sys.executable, "research.py", "--timeout", "180"],
    input=question.encode("utf-8"), capture_output=True, check=False,
)
if run.returncode:
    raise RuntimeError(run.stderr.decode("utf-8", errors="replace").strip())
answer = json.loads(run.stdout)
```

Use the full path to `research.py` when calling from another directory. Pass the question through stdin. Do not interpolate it into a shell command. A successful research call returns a single JSON object like this one.

```json
{
  "findings": [{"fact": "Example domains are reserved for documentation.", "source_url": "https://www.iana.org/help/example-domains"}],
  "limitations": [],
  "receipt": {"hosted_search_observed": true, "distinct_source_urls": 1}
}
```

The wrapper requires a completed hosted search, a subsequent answer and completion of that same turn. Any further event invalidates the receipt. The count covers distinct URL strings in the final answer. Repeated URLs count once. A search may return empty findings and zero sources. Review the linked evidence for each claim.

## Exit codes and troubleshooting

Research and self-test calls write UTF-8. Inspect the exit code before reading the result. Use full option names. Run `python research.py --help` to see the options.

| Exit | Standard output | Standard error |
| --- | --- | --- |
| 0 | One JSON result for research or the offline check | Empty |
| 1 | Empty | One JSON object with an `error` string |
| 2 | Empty | Usage text identifying the invalid option or value |

`--help` and `--version` print plain text and exit successfully. Run `--self-test` on its own. The version check and research step have separate deadlines.

| Symptom | Next step |
| --- | --- |
| Self-test reports a missing file | Extract the full package into a new folder and rerun the check. |
| Worker missing or wrong version | Check the trusted executable with `--version` and pass its full path with `--codex`. |
| Version check timed out | Check the local installation. The 15-second version deadline is fixed. |
| Research timed out | The default is 180 seconds. Use a positive whole number, for example `--timeout 300`, for a longer search. |
| Invalid question | Check UTF-8 encoding and the 12,000-character limit. In Python, send bytes to preserve line endings. |
| Worker output exceeded the limit | Narrow the question. Each worker invocation accepts up to 8 MiB of stdout and 1 MiB of stderr. |

Raw worker diagnostics stay out of the result.

## What is isolated

Each research call has its own temporary working directory. A separate session process owns it and watches a pipe held by the CLI or MCP server. The session stops the worker and releases the directory on timeout or if that process exits. An AI app may keep its MCP server running after you close a conversation.

- On Windows, the host must support a Job Object for each worker and its descendants.
- On Linux and macOS, the session terminates the worker's process group. A descendant that starts a separate session or leaves the group is outside that cleanup mechanism.

The profile requests minimal filesystem reads, shell networking off, no approval prompts and the MXC sandbox on Windows. It requests that shell, connector, browser and delegation features be disabled. It also requests an ephemeral session, skips the user's Codex config file and exec-policy rules, and sets the project instruction byte limit to zero. The CLI still uses its sign-in environment and contacts the provider for the model and hosted search.

Enforcement depends on the trusted CLI and its sandbox. On 0.171.0, offline prompt inspection displayed generic patch, MCP resource and collaboration tools. During a live hosted search, the model also reported seeing descriptions for those tools. The feature listing reported `unified_exec` enabled despite the disable request. The pinned CLI exposes events for activity it reports. We found no documented `exec` option that enforces a hosted-search-only tool list. The wrapper withholds findings on unexpected events. That check happens after the reported action. The complete set of callable tools remains unverified.

Send public questions only. The wrapper cannot detect every private detail in a question. Treat returned text and links as untrusted. The wrapper checks citation format and never fetches the cited pages itself. Review evidence before acting on a finding.

## Tests and license

Run `python -B -m unittest -v` from this folder for the offline suite. It covers the Python example, CLI diagnostics, receipts, URL format, worker lifecycle and portable package. Tests specific to other operating systems are skipped. The MCP tests require the optional SDK. All use synthetic inputs or fake workers. A live check with the IANA example is separate and may incur usage.

After the tests pass, run `python -B build_release.py` to create a versioned ZIP and adjacent `.sha256` file in `dist`. Compare the checksum with `Get-FileHash -Algorithm SHA256 .\dist\*.zip` in PowerShell or run `shasum -a 256 -c restricted-web-research-0.2.0.zip.sha256` inside the download directory with both files present. See the [change log](CHANGELOG.md) for version history.

Licensed under GPL-2.0-or-later. See [LICENSE](LICENSE).
