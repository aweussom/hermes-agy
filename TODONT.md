# TODONT

Things tried that did not work, or work but are not worth doing. Each
entry: what was tried, the verdict, and why not. The agy probes behind the
design are in agentry's repo (TODO.md "Hermes provider plugin", TODONT.md
"Handing agy MCP servers through ACP mcpServers for long tool calls",
`_bench/agy_mcp_*`).

## Handing Hermes' tools to agy in ACP `session/new` `mcpServers`

Tried 2026-12-05 (agentry `_bench/agy_mcp_hold_probe.py`, agy 1.5.25).

**Verdict:** no; use `<gemini-dir>/config/mcp_config.json`.

**Why not:** agy gives ACP-provided MCP servers a fixed 3-minute call
timeout ("timed out after 3m0s: context deadline exceeded"); a
`timeoutSeconds` field there is ignored. A held call must outlive Hermes'
approval wait (`approvals.timeout`, default 300 s) plus the tool's run
time. The config file honours `timeoutSeconds` (-1 held 200 s; 300 s with
400). Its catch: it is read at launch, hence the fixed shim entry.

## `"*"` or `"tools": {"eager": true}` to make every config tool eager

Tried 2026-12-05 (agentry `_bench/agy_mcp_dynamic_probe.py`).

**Verdict:** neither works; name every tool.

**Why not:** `tools` maps tool names to `{eager, background}`. `"eager":
true` at that level makes agy skip the whole server ("cannot unmarshal
bool into ... McpServer.tools.eager", agy's log). A `"*"` entry parses but
matches nothing: the model reported NO TOOL for every tool. Without an
eager entry a config tool sits behind `call_mcp_tool`, which the lean
agent does not have.

## Linking the repo root as the Hermes plugin directory

Tried 2026-12-06.

**Verdict:** link `agy_acp/` only.

**Why not:** Hermes fingerprints every file under a plugin directory
(`providers/plugin_reload.py` `tree_fingerprint`) at import. With the repo
root linked it walked `.venv-hermes` and then looped through
`_scratch/hermes-home/plugins/model-providers/agy-acp` back into the repo:
`import run_agent` never returned.

## Testing through `hermes chat -q --oneshot`

Tried 2026-12-06 on a fresh scratch Hermes home.

**Verdict:** use `run_agent.AIAgent` directly for plugin tests.

**Why not:** the first launch starts a background install of default
plugins (pm runtime, network) and the one-shot query goes through the
gateway; it printed nothing and hung for 400 s, with `-v` refused
("Unsupported gateway CLI options"). AIAgent runs the same agent loop
(system prompt, tool schemas, dispatch, approvals) in-process.

**Update 2026-12-06:** wrong diagnosis. The hang was the junction loop of
the entry above (the plugin dir linked to the repo root), not the CLI.
With `agy_acp/` linked, `hermes chat -Q --oneshot -q ...` answers, and
`--resume <id>` in a second invocation reaches the same agy session: the
gateway daemon (`hermes gateway run --idle-exit`) runs the agent and
keeps the plugin's agy process alive between CLI calls, so the resumed
question went to agy as its 43 characters. Both routes are usable;
AIAgent stays the quicker test.

## agy's per-tool `background: "always"` for parallel tool calls

Tried 2026-12-06 (`_bench/live_loop.py --task`, gemini-4-neon low; the
value set is `"off"` | `"always"`, from agy's own error for a bad value).

**Verdict:** leave it off; serial calls are cheaper.

**Why not:** by default agy runs the calls of one model step one after
another (each is its own Hermes round trip, no model work in between).
With `"always"` both read_file calls did arrive together and came back to
Hermes as one batch, but agy runs them as background tasks and offers the
model its `manage_task` tool to wait on them: the model called it twice
(denied by our hook) and spent an extra step. Input tokens for the same
task: 5,007 against 2,375. Allowing `manage_task` would add agy's harness
behaviour back. Serial calls cost only latency.

## Reaching the macOS Keychain login over ssh through a running tmux server

Tried 2026-12-06 on the Mac (macOS 27.2, agy 1.5.25, Byobu over tmux).

**Verdict:** does not work; run live checks in Terminal.app
(`_bench/mac_live.sh`).

**Why not:** an ssh session gets its own security session in which the
login keychain is locked (`security show-keychain-info`: "User
interaction is not allowed"), so agy reports "Please sign in" even though
the login is in the Keychain. The idea was that a tmux server started from
Terminal.app would carry the GUI session, so a detached `tmux new-session`
created over ssh would inherit it. The running Byobu server gave the same
"Please sign in". Not tried: `security unlock-keychain` over ssh (needs
the password typed into the session).
