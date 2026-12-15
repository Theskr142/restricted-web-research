<a href="https://theskr142.github.io/#research"><img align="right" src="https://theskr142.github.io/assets/web-logo.png" width="56" alt="Restricted web research for agents project page"></a>

# Restricted web research for agents

Give an agent a way to look up a public fact without passing its chat history, files, or account connectors into the research prompt. A caller sends one question on standard input. A separate Codex CLI worker searches the web, and the caller gets JSON with findings, source links, and limitations.

The wrapper reports success only after it observes a completed hosted search, a subsequent answer, and completion of that same turn. Any further event invalidates the receipt. The receipt counts the distinct URL strings in the answer. Review each source to see whether it supports the claim.

[Watch the 12-second walkthrough](https://theskr142.github.io/#research) · [Jump to setup](#try-it-on-windows)

<a href="https://theskr142.github.io/#research"><img src="https://theskr142.github.io/assets/web-poster.png" width="760" alt="The IANA example with one source link and an observed search receipt."></a>

<details>
<summary>View the animated example here</summary>

<img src="https://theskr142.github.io/assets/web.gif" width="760" alt="A public question about example.com leads to an IANA source and a search receipt.">

This illustration formats the [sample JSON](#calling-from-another-agent) for readability. Check the linked evidence before using a finding.

</details>

## Try it on Windows

You need Windows, Python 3.10 or later, and a trusted Windows Codex CLI reporting `codex-cli 0.171.0`. The wrapper uses the Python standard library. The exact CLI version matters because feature names and isolation settings can change. The signed-in Codex account supplies the model and hosted search and may incur usage.

1. Download the repository, keep its files together, and open PowerShell in that folder. Run `python --version` to check your interpreter.
2. If you already use Codex, run `codex.exe --version` and `codex.exe login status`. For a first sign-in, run `codex.exe login` in your own terminal.
3. If the exact version is missing, download the archive for your Windows architecture from the [official 0.171.0 release](https://github.com/openai/codex/releases/tag/rust-v0.171.0). Extract the whole archive to a folder of your choice. On x64 the executable is named `codex-x86_64-pc-windows-msvc.exe`. Use its full path for the version and login checks and pass that path to the wrapper with `--codex`.

With a trusted `codex.exe` on PATH, run this smoke test.

```powershell
'What does IANA reserve example.com for? Cite IANA.' | python research.py
```

For an extracted or managed installation, this example uses a placeholder path. Substitute the location of your trusted executable.

```powershell
$worker = 'C:\Tools\Codex\codex-x86_64-pc-windows-msvc.exe'
& $worker --version
& $worker login status
'What does IANA reserve example.com for? Cite IANA.' | python research.py --codex $worker
```

Bare executable names are resolved against absolute directories in PATH. The worker inherits the calling process's authentication environment. If your host has several Codex accounts, select the active signed-in home for this PowerShell session through `$env:CODEX_HOME`. Keep credentials out of the question.

Send 1 to 12,000 Unicode characters as UTF-8. An initial UTF-8 BOM and one trailing pipeline line ending are accepted. For international text piped from Windows PowerShell 5.1, set `$OutputEncoding = [Text.UTF8Encoding]::new($false)` first.

## Calling from another agent

Any agent that can start a local process on the Windows host can use this interface. For example, given a public question in a Python string:

```python
import json
import subprocess
import sys

run = subprocess.run(
    [sys.executable, "research.py", "--timeout", "180"],
    input=question, encoding="utf-8", capture_output=True, check=False,
)
if run.returncode:
    raise RuntimeError(run.stderr.strip())
answer = json.loads(run.stdout)
```

Set the script path to your installation. Pass the question through stdin. Do not interpolate it into a shell command. On success stdout contains a single JSON object:

```json
{
  "findings": [{"fact": "Example domains are reserved for documentation.", "source_url": "https://www.iana.org/help/example-domains"}],
  "limitations": [],
  "receipt": {"hosted_search_observed": true, "distinct_source_urls": 1}
}
```

A successful search may return an empty findings array. Exit code 0 means stdout contains one JSON result. Input, worker, and validation errors return exit code 1 with an empty stdout and a JSON `error` on stderr. Invalid command-line options return exit code 2 and usage text. The version check has its own 15-second deadline. The research worker has a 180-second default deadline, adjustable with `--timeout`. Each invocation accepts up to 8 MiB of worker stdout and 1 MiB of worker stderr. Raw diagnostics stay out of the result.

## What is isolated

Each CLI call has its own temporary working directory. A Windows Job Object contains each worker and its descendants. A separate session process owns the directory and watches a pipe held by the calling CLI. It stops the active worker and releases the directory on timeout or if the calling CLI is forcibly closed. The host must allow creation of the job.

The profile requests the Windows MXC sandbox, minimal filesystem reads, shell networking off, and no approval prompts. It requests that shell, connector, browser and delegation features be disabled. It also requests an ephemeral session, skips the user's Codex config file and exec-policy rules, and sets the project instruction byte limit to zero. The CLI still uses its sign-in environment and contacts the provider for the model and hosted search.

Enforcement depends on the trusted CLI and its sandbox. On 0.171.0, offline prompt inspection displayed generic patch, MCP resource and collaboration tools. During a live hosted search, the model also reported seeing descriptions for those tools. The feature listing reported `unified_exec` enabled despite the disable request. The pinned CLI exposes events for activity it reports. We found no documented `exec` option that enforces a hosted-search-only tool list. The wrapper withholds findings on unexpected events. That check happens after the reported action. The complete set of callable tools remains unverified.

Send public questions only. The model provider receives the question, and the wrapper cannot detect every private detail in one. Treat all returned text and links as untrusted. The wrapper checks citation format and never fetches the cited pages itself. Review evidence before acting on a finding. For a hosted-only agent, another OS, or another research backend, an adapter and separate testing would be needed.

## Tests and license

Run `python -m unittest -v` from this folder for offline tests. These exercise input handling, receipts, URL format, and the Windows worker lifecycle without using an account. For a live check, run the IANA example and inspect its cited page and receipt.

Licensed under GPL-2.0-or-later. See [LICENSE](LICENSE).
