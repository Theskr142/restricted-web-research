# Connect your AI app

The optional Model Context Protocol (MCP) server lets an AI app call one tool named `research_public_web`. It takes a single string named `question` and returns the same findings, source links, limitations and receipt as the [command line](README.md#calling-from-another-agent).

Use an app that can start a **local stdio MCP server**. The app can use a different model from the research worker. A signed-in Codex CLI still performs every search on the machine running this server. The server opens no listening port. A chat app that only accepts hosted URLs needs a different integration.

## 1. Check the command line

Follow the [setup instructions](README.md#setup) first. Run the offline check, confirm your trusted executable reports `codex-cli 0.171.0`, and verify sign-in in the same user environment your AI app will use. Live calls may incur usage.

## 2. Generate settings for this computer

Open a terminal inside the extracted release. The commands create a separate Python environment for the optional MCP SDK. The CLI alone uses only the standard library.

### Windows PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-mcp.txt
.\.venv\Scripts\python.exe research_mcp.py --print-config
```

### Linux and macOS

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-mcp.txt
.venv/bin/python research_mcp.py --print-config
```

If the executable is outside PATH, append `--codex` followed by its quoted absolute path to the last command. You can also set the worker deadline with `--timeout 180`. The generator resolves local paths and prints settings without sending a question, signing in or editing your app.

## 3. Add the server

Merge the generated entry into your app's MCP settings. Keep existing servers. If the app uses a form, choose stdio, enter the `command` and put each item in `args` in a separate field. Use the actual values without JSON quotes or escapes. For example, `"C:\\Tools\\python.exe"` in JSON becomes `C:\Tools\python.exe` in a form. Keep these machine-specific settings local and regenerate them if you move the folder.

Restart or reload the integration. Check that the app lists `research_public_web`. If the app sets a separate tool timeout, allow time for the 15-second version check, the research deadline (180 seconds by default) and process startup. For the default settings, 225 seconds is a reasonable starting point.

## 4. Try one public question

Ask your AI app to use the tool with this input. Approve the call only if you want a live search.

```json
{"question": "What does IANA reserve example.com for? Cite IANA."}
```

A successful call returns both JSON text and structured content. The receipt counts distinct cited URLs. Review the evidence before using a claim. A failed call sets `isError` and returns a short explanation.

Each call has its own session. The session watches a pipe held by the MCP server and stops its local worker if the server exits. Closing an app window may leave the server running. Use the app's cancellation control to stop a pending call. Work already sent to the provider may still count toward usage.

Only pass public text. Your AI app chooses the question it supplies, so review the proposed argument if your app supports approval. The server accepts no shell command, worker path or model setting from the tool call. It does not control your app's other tools or prevent your app from including private information in a question.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| No tool appears | Confirm the app supports stdio and uses the generated Python executable. Run `--print-config` with that same interpreter. |
| The server appears to hang in a terminal | Without `--print-config` the server waits for MCP messages on stdin. Run it through the app. |
| CLI works but the AI app reports sign-in failure | Confirm the app runs as the same OS user with the intended Codex home. Keep credentials out of the client settings and questions. |
| The call stops early | Review the client timeout and [CLI diagnostics](README.md#exit-codes-and-troubleshooting). |

To test the connection locally without a real search, run `python -B -m unittest -v test_mcp` with the virtual environment's Python. The tests use the actual SDK and session with a simulated research call.
