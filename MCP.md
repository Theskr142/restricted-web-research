# Connect your AI app

The optional Model Context Protocol (MCP) server lets an AI app call one tool named `research_public_web`. It takes a single string named `question`. With **Mwmbl**, your AI writes the answer from search results without a Codex account, CLI or API key.

Use an app that can start a **local stdio MCP server**. Any model in that app can use the tool if the app enables tool calls. The server opens no listening port. A chat app that only accepts hosted URLs needs a different integration. A script can call the [JSON command line](README.md#calling-from-another-agent) directly.

## 1. Check the command line

Extract the full ZIP and follow [Search without an account](README.md#search-without-an-account). Open a terminal in the extracted folder. Use Python 3.10 or later.

## 2. Generate settings for this computer

These commands create a separate Python environment for the MCP SDK and print settings for Mwmbl. They do not send a question or edit your AI app.

### Windows PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-mcp.txt
.\.venv\Scripts\python.exe research_mcp.py --provider mwmbl --print-config
```

### Linux and macOS

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-mcp.txt
.venv/bin/python research_mcp.py --provider mwmbl --print-config
```

Check that the printed `args` list contains `"--provider", "mwmbl"`. The default search deadline is 30 seconds. Set a different deadline by appending `--timeout 60` to the last command.

## 3. Add the server

Merge the generated entry into your app's MCP settings. Keep existing servers. If the app uses a form, choose stdio, enter the `command` and put each item in `args` in a separate field. Use the actual values without JSON quotes or escapes. For example, `"C:\\Tools\\python.exe"` in JSON becomes `C:\Tools\python.exe` in a form. Keep these machine-specific settings local and regenerate them if you move the folder.

Restart or reload the integration. Check that the app lists `research_public_web` and mentions Mwmbl. If the app sets its own tool timeout, allow at least 45 seconds for the default search deadline and process startup.

The server runs anonymous calls one at a time and waits at least one second between them. Queue time counts toward each call's overall deadline. Other users and processes sharing the same public IP can also use the [provider's quota](https://developer.mwmbl.org/).

## 4. Try one public question

Try asking your AI app to use `research_public_web` to explain what example.com is for and cite a relevant source. It should send short public keywords. Approve the call only if you want a live search.

```json
{"question": "IANA example domains"}
```

A successful call returns both JSON text and structured content. Mwmbl accepts up to 512 characters. Each entry in `results` contains a title, snippet and HTTPS source URL. Your AI can select relevant sources, write a summary and flag gaps. Search snippets may be incomplete. No linked page is opened. A failed call sets `isError` and returns a short explanation.

Each active search has its own session. The session watches a pipe held by the MCP server and stops its local worker if the server exits. Closing an app window may leave the server running. Use the app's cancellation control to stop a pending call. Work already sent to the provider may still count toward usage.

Only pass public text. Your AI app chooses the question it supplies, so review the proposed argument if your app supports approval. The server accepts no shell command, destination, provider, worker path or model setting from the tool call. It does not control your app's other tools or prevent your app from including private information in a question.

## Optional Codex mode

If you want a separate Codex worker to write cited findings, follow [Research with Codex](README.md#research-with-codex). In step 2, replace `--provider mwmbl` with `--provider codex`. If needed, append `--codex` followed by the quoted path to the trusted executable. A signed-in Codex account is required for this mode and usage may be billed. Allow about 225 seconds for the default version check, 180-second research deadline and startup.

The Codex provider accepts up to 12,000 characters and returns `findings` with a hosted search receipt. Older configurations that omit the provider still select Codex. Neither mode falls back to the other.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| No tool appears | Confirm the app supports stdio and uses the generated Python executable. Run `--print-config` with that same interpreter. |
| Unexpected Codex prompt | Regenerate the configuration with `--provider mwmbl --print-config`, replace the old entry and reload your app. |
| The server appears to hang in a terminal | Without `--print-config` the server waits for MCP messages on stdin. Run it through the app. |
| CLI works but the AI app reports sign-in failure | Confirm the app runs as the same OS user with the intended Codex home. Keep credentials out of the client settings and questions. |
| The call stops early | Review the client timeout and [CLI diagnostics](README.md#exit-codes-and-troubleshooting). |

To test the connection locally without a real search, run `python -B -m unittest -v test_mcp` with the virtual environment's Python. The tests use the actual SDK and session with simulated research calls.
