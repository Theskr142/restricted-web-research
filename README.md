# Restricted web research for agents

Give an agent a way to look up a public fact without passing its chat history, files, or account connectors into the research prompt. A caller sends one question on standard input. A separate Codex CLI worker searches the web, and the caller gets JSON with findings, source links, and limitations.

The wrapper reports success only after observing a completed hosted search event and a completed turn. This helps a caller distinguish “the search ran and found little” from “the worker could not sign in.” A receipt confirms tool use. It does not establish that each citation supports a claim.

## Try it on Windows

You need Windows, Python 3.10 or later, and a trusted, signed-in Windows Codex CLI reporting `codex-cli 0.171.0`. The wrapper uses only the Python standard library. It checks the CLI version because feature names and isolation settings can change between releases. Live testing used Python 3.12. The Codex account supplies the model and hosted search and may incur usage.

Download the repository and open PowerShell in its folder. With `codex.exe` on PATH, run:

```powershell
'What does IANA reserve example.com for? Cite IANA.' | python research.py
```

For a managed installation, supply the absolute path with `--codex`. The worker inherits your normal Codex authentication environment. If your host maintains more than one account directory, select its active signed-in home for this process. A stale copy may still exist after an account has moved. Never put a credential in the question.

The question must be UTF-8. For international text piped from Windows PowerShell 5.1, set `$OutputEncoding = [Text.UTF8Encoding]::new($false)` first.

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

A successful search may return an empty findings array. On worker, validation, or timeout errors the caller receives a nonzero exit status. Common worker failures have short diagnostics on stderr. The wrapper does not pass raw worker logs to the caller.

## What is isolated

The worker starts an ephemeral session in a new temporary directory. The profile requests minimal filesystem reads, disables shell networking and execution tools, ignores project rules and user configuration, and disables connectors, browser control and agent delegation. Hosted web search and the provider connection remain available. Enforcement depends on the trusted Codex executable and its Windows sandbox. The wrapper is a local command, without a server or plugins to install.

Send public questions only. The model provider receives the question, and the wrapper cannot detect every private detail in one. Treat all returned text and links as untrusted. The wrapper checks citation format and never fetches the cited pages itself. Review evidence before acting on a finding. For a hosted-only agent, another OS, or another research backend, an adapter and separate testing would be needed.

## Tests and license

Run `python -m unittest -v` from this folder for offline tests. The tests exercise the event and output contract without using an account. For a live check, run the IANA example and inspect its cited page and receipt.

Licensed under GPL-2.0-or-later. See [LICENSE](LICENSE).
