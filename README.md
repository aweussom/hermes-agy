# hermes-agy

A [Hermes Agent](https://github.com/NousResearch/hermes-agent) model-provider
plugin that runs Hermes on Google's Antigravity CLI (`agy acp`), so the
Gemini quota of a Google AI plan does Hermes' work.

What it does differently from a "prompt the CLI each step" provider:

- **One persistent `agy acp` process**, running a lean custom agent (no
  agy harness prompt, no agy tools of its own).
- **Hermes' tools are served to agy over MCP.** When the model calls one,
  agy's MCP call is *held open* and handed to Hermes as an ordinary tool
  call. Hermes runs the tool (with its own approvals), and the next request
  carries the result, which answers the held call: agy's turn continues
  where it was. The history is never re-sent.
- **Text streams** to Hermes as agy produces it.
- **Each Hermes conversation is one agy session.** A follow-up message is
  sent alone; agy's prompt cache does the rest. A history that no longer
  matches (compression, an edit, a retry after an error) opens a fresh
  session with the history flattened once.

Measured on 2026-12-06 with real Hermes (`_bench/hermes_agent_run.py`,
gemini-4-neon, low effort): a two-file read-and-add task, then "write the
sum to a file", ran as **one agy session and two prompts**. The first
prompt carried Hermes' system prompt (7.5k chars), the follow-up 72 chars;
the second turn's 5,096 input tokens included 3,818 cache reads.

## Status

Working prototype, tested on Windows 11 with agy 1.5.25 and Hermes
081854ff. Not packaged. See TODO.md for what is missing and TODONT.md
for what was tried and dropped.

## Requirements

- agy (Google Antigravity CLI), signed in once with your Google account
  (`agy`, then log in). The plugin uses its own gemini dir
  (`~/.gemini-hermes-agy-oauth`). On Windows the login lives in the OS
  keyring and reaches that dir by itself. On Linux agy keeps it as a file
  in `~/.gemini/antigravity-cli/`; the plugin links that file into its own
  dir at start and changes nothing else in `~/.gemini`. Without a browser
  (SSH): `ssh -t host 'agy -p "Reply with exactly: OK"'`, open the URL it
  prints elsewhere and paste the code back within about a minute.
  On macOS the login is in the Keychain, which an ssh session cannot
  open (agy then says "Please sign in"): run Hermes from a terminal on
  the Mac itself. A Hermes gateway started there keeps serving CLI calls
  that arrive over ssh.
- Hermes Agent with model-provider plugins (`external_process` profiles).
- Python 3.11+ (whatever runs Hermes; the hook and MCP shim run under the
  same interpreter with `-I`).

**Terms:** Google's Antigravity terms (§6) forbid third-party access to the
service with your login, and accounts have been suspended for it. This
plugin drives the official CLI, but it is still a third-party harness on
top of it. Your call. `HERMES_AGY_AUTH=api-key` with `GEMINI_API_KEY` uses
per-token Gemini API billing instead.

## Install

Link (or copy) the `agy_acp/` folder, not the repo root, into your Hermes
home:

```powershell
cmd /c mklink /J "$env:USERPROFILE\.hermes\plugins\model-providers\agy-acp" "D:\path\to\hermes-agy\agy_acp"
```

```bash
ln -s /path/to/hermes-agy/agy_acp ~/.hermes/plugins/model-providers/agy-acp
```

Then in `config.yaml`:

```yaml
model:
  default: "gemini-4-neon"
  provider: "agy-acp"
```

Environment knobs: `HERMES_AGY_AUTH` (`oauth` default, or `api-key`),
`HERMES_AGY_COMMAND` (path to agy), `HERMES_AGY_WIRE_LOG` (JSONL log of
every ACP and MCP message: contains your conversation, keep it local).

Under the Hermes CLI the agent runs in Hermes' gateway daemon, which
keeps the plugin, and so agy and its sessions, alive between `hermes
chat` invocations (`--resume` continues the same agy session). Hermes
stages a copy of the plugin under `$HERMES_HOME/runtime/provider-plugins/`;
restart the gateway after changing the plugin.

## How it works

```
Hermes AIAgent ──create(messages, tools)──▶ HermesAgyClient (client.py)
                                              │  Engine: conversations ↔ agy sessions
                                              ▼
                                   AgyRuntime (runtime.py) ──ACP stdio──▶ agy acp --agent hermes-agy
                                              ▲                               │ MCP stdio
                                   McpBridge (bridge.py) ◀──TCP localhost── mcp_shim.py
```

- agy reads `<gemini-dir>/config/mcp_config.json` only at launch, so that
  file names a fixed server: `mcp_shim.py`, which relays to the plugin's
  localhost bridge (token-checked). Every tool name Hermes has offered so
  far is listed `eager` (agy hides non-eager config tools behind a
  meta-tool the lean agent does not have), with `timeoutSeconds: -1`
  (calls given to agy through ACP time out after 3 minutes; a Hermes
  approval can take longer).
- A request bringing a tool name agy was not started with restarts agy
  when no turn is in flight (conversations then continue in new sessions).
- `hagy_hook.py` (agy PreToolUse hook) allows only Hermes' tools
  (`mcp_h_*`); agy's permission requests for those are answered "allow",
  because Hermes applies its own approval policy when it runs the tool.
- Parallel calls: agy runs the calls of one model step one after another
  (observed), so each comes back to Hermes as its own round trip, with no
  model work in between (agy's `background` tool flag batches them but
  costs an extra model step: TODONT). Calls that do arrive together are batched (0.8 s
  quiet window). A held call Hermes never answers (it drops duplicates and
  calls over its limits) is answered with an error.

## Tests

```powershell
python -m unittest -v tests.test_client          # offline: real runtime/bridge/shim/hook, fake agy
python _bench\live_loop.py [--slow 200]            # live agy, minimal agent loop (oauth quota)
$env:HERMES_HOME="...\_scratch\hermes-home"; .venv-hermes\Scripts\python.exe _bench\hermes_agent_run.py
```

The last needs a Hermes install (`.venv-hermes`, built from a hermes-agent
checkout with `uv sync --frozen` and `UV_PROJECT_ENVIRONMENT` pointing
here) and a scratch Hermes home with the plugin linked (see Install).
