# hermes-agy

A [Hermes Agent](https://github.com/NousResearch/hermes-agent) model-provider
plugin that runs Hermes on Google's Antigravity CLI (`agy acp`), so the
Gemini quota of a Google AI plan does Hermes' work.

What it does differently from a "prompt the CLI each step" provider:

- **One persistent `agy acp` process**, running a lean custom agent (no
  agy harness prompt, no agy tools of its own).
- **Hermes' tools are served to agy over MCP.** The model calls them as
  native tools, not as tags in its text. When it calls one, agy's MCP call
  is *held open* and handed to Hermes as an ordinary tool call. Hermes runs
  the tool (with its own approvals), and the next request carries the
  result, which answers the held call: agy's turn continues where it was.
  The history is never re-sent.
- **Text and reasoning stream** to Hermes as agy produces them.
- **Each Hermes conversation is one agy session.** A follow-up message is
  sent alone; agy's prompt cache does the rest. A history that no longer
  matches (compression, an edit, a retry after an error) opens a fresh
  session with the history flattened once. Several conversations run at
  once in the same agy process.

Measured on 2026-12-06 with real Hermes (`_bench/hermes_agent_run.py`,
gemini-4-neon, low effort): a two-file read-and-add task, then "write the
sum to a file", ran as **one agy session and two prompts**. The first
prompt carried Hermes' system prompt (about 6k chars), the follow-up 72
chars; the second turn read about 6.4k of its tokens from agy's cache.
Hermes' auxiliary calls go through the plugin too: a session title costs
about 740 input tokens and 3 to 7 s.

## Status

Working prototype, not packaged, never published. Checked live on
2026-12-06 with agy 1.5.25 and Hermes 081854ff on:

| Platform | Offline tests | Live loop | Real Hermes (AIAgent, CLI, `--resume`) |
|---|---|---|---|
| Windows 11 | pass | pass | pass |
| Linux, Raspberry Pi 4 (Debian 13, aarch64) | pass | pass | pass |
| macOS 27.2, Mac Studio (arm64) | pass | pass | pass |

See TODO.md for what is missing (Android, per-step token counts) and
TODONT.md for what was tried and dropped.

## Hermes features covered

- Chat, tools, streaming, parallel tool calls, cancellation of a held call.
- Model picker from `agy models` (base models; effort chosen separately,
  `low`/`medium`/`high`).
- `/usage` from `agy usage --json` (oauth only): agy's plan windows per
  model family.
- Auxiliary calls (titles, compression) through Hermes' `call_llm`.
- Several Hermes processes at once (the gateway daemon plus a script or a
  second CLI) sharing the plugin's gemini dir.

## Requirements

- agy (Google Antigravity CLI), signed in once with your Google account
  (`agy`, then log in). The plugin uses its own gemini dir
  (`~/.gemini-hermes-agy-oauth`). Where agy keeps the login differs:
  - **Windows:** the OS keyring, which reaches the plugin's dir by itself.
  - **Linux:** a file in `~/.gemini/antigravity-cli/`. The plugin links
    that file into its own dir at start (symlink, else hardlink, else
    copy) and changes nothing else in `~/.gemini`.
  - **macOS:** the Keychain, which reaches the plugin's dir by itself.
  - **Headless Linux (ssh, no browser):** `ssh -t host 'agy -p "Reply with exactly: OK"'`,
    open the URL it prints elsewhere and paste the code back within about
    a minute.
- Hermes Agent with model-provider plugins (`external_process` profiles).
- Python 3.11+ (whatever runs Hermes; the hook and MCP shim run under the
  same interpreter with `-I`). macOS's system Python is 3.9: use Hermes'
  own (uv's) Python.

**Terms:** Google's Antigravity terms (§6) forbid third-party access to the
service with your login, and accounts have been suspended for it. This
plugin drives the official CLI, but it is still a third-party harness on
top of it. Your call. `HERMES_AGY_AUTH=api-key` with `GEMINI_API_KEY` uses
per-token Gemini API billing instead.

## Install

agy: `curl -fsSL https://antigravity.google/cli/install.sh | bash` on
Linux and macOS (x64 and arm64; it installs to `~/.local/bin`).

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

For contrast, how [hermes-antigravity-oauth](https://github.com/neerazz/hermes-antigravity-oauth)
(read at `e4d0752`, 2026-11-15) drives agy: it keeps one agy worker on
stream-json stdin and writes each Hermes request to it as a user message.
Tools are described in the prompt and the model emits `<tool_call>` tags
in its text, which ends agy's turn; the tool result goes in as the next
user message (only the new messages, while the history still matches).
When agy reaches for one of its own tools, the stream translates the call
for Hermes and terminates the worker, as it does when the model, effort
or workspace rules change, or the history stops matching: the next
request starts a new agy and sends the whole transcript again. One
conversation holds the worker at a time; a request arriving meanwhile
runs as a one-shot agy with the full transcript.

This plugin keeps agy and its sessions alive instead:

- **The process lives as long as Hermes does.** agy is restarted only to
  learn a tool name it was not started with, and only when no turn is in
  flight; a failed turn closes its session, not the process.
- **A tool call does not end agy's turn.** The call is held open across
  Hermes' round trip, so the model resumes inside the same turn rather
  than reading its own transcript back as a new prompt.
- **Every conversation keeps its own session,** side by side in the one
  process, so a second conversation neither waits for the first nor
  pays for a cold start and a full re-send.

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
  localhost bridge (token-checked; the token is in an owner-only file
  whose path the shim gets, not in the config or on a command line). Every tool name Hermes has offered so
  far is listed `eager` (agy hides non-eager config tools behind a
  meta-tool the lean agent does not have), with `timeoutSeconds: -1`
  (calls given to agy through ACP time out after 3 minutes; a Hermes
  approval can take longer).
- Writing that file and launching agy happen under a file lock in the
  gemini dir, held until agy has listed the tools, so one Hermes process'
  agy never connects to another's bridge. Each agy gets its own log file
  (`antigravity-cli/log/hermes-agy-acp-<pid>-<n>.log`; day-old ones are
  removed).
- A request bringing a tool name agy was not started with restarts agy
  when no turn is in flight (conversations then continue in new sessions).
- `hagy_hook.py` (agy PreToolUse hook) allows only Hermes' tools
  (`mcp_h_*`); agy's permission requests for those are answered "allow",
  because Hermes applies its own approval policy when it runs the tool.
  A call to a tool the current request did not offer is refused before it
  reaches Hermes.
- Parallel calls: agy runs the calls of one model step one after another
  (observed), so each comes back to Hermes as its own round trip, with no
  model work in between (agy's `background` tool flag batches them but
  costs an extra model step: TODONT). Calls that do arrive together are
  batched (0.8 s quiet window). A held call Hermes never answers (it drops
  duplicates and calls over its limits) is answered with an error.
- A turn that fails, times out or is abandoned mid-stream is cancelled in
  agy and never continued: the next request opens a new session. Tool
  calls nobody comes back for are answered with an error after
  `HERMES_AGY_HELD_IDLE_S` (default 6 hours).
- agy reports token usage only when its turn ends, so Hermes sees 0 for
  the steps that hand back tool calls and the whole turn on the last one.

## Tests

```powershell
python -m unittest -v tests.test_client tests.test_usage   # offline: real runtime/bridge/shim/hook, fake agy
python _bench\live_loop.py [--slow 200]                      # live agy, minimal agent loop (oauth quota)
python _bench\live_concurrent.py                             # two conversations at once
$env:HERMES_HOME="...\_scratch\hermes-home"; .venv-hermes\Scripts\python.exe _bench\hermes_agent_run.py
.venv-hermes\Scripts\python.exe _bench\hermes_aux_run.py      # Hermes title generation
.venv-hermes\Scripts\python.exe _bench\hermes_compress_run.py # a compression-sized aux call
```

The Hermes benches need a Hermes install (`.venv-hermes`, built from a
hermes-agent checkout with `uv sync --frozen` and `UV_PROJECT_ENVIRONMENT`
pointing here) and a scratch Hermes home with the plugin linked (see
Install). `_bench/mac_live.sh` runs the live checks in one go on a Mac.
Live benches spend Google quota.

## Support and terms

A personal project, published as it is: no support promise, and it may
change without notice. Bug reports are welcome.

The plugin drives Google's Antigravity CLI with your own login or API
key. Whether your Google plan's terms allow using its quota from another
harness is for you to check; that risk is yours.

## Licence

MIT, see [LICENSE](LICENSE).
