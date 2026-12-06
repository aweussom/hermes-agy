# Working on hermes-agy

A Hermes model-provider plugin over one persistent `agy acp`. README.md
says how to use it; TODO.md and TODONT.md hold open work and dead ends
(read TODONT before proposing anything structural).

## Layout

- `agy_acp/` is the plugin as Hermes loads it (link this folder, never
  the repo root: Hermes fingerprints the whole plugin dir).
  - `__init__.py` profile (`agy-acp`): `create_client`, model list,
    `/usage`, and `build_api_kwargs_extras` passing Hermes' `session_id`
    and effort as `_hagy_session_id` / `_hagy_effort` into `create()`.
  - `client.py` the OpenAI facade and the Engine (conversation ↔ agy
    session mapping, held calls, flattening, streaming).
  - `runtime.py` the agy process: ACP plumbing, lean agent, hook,
    mcp_config.json, start lock, login sharing, model ids.
  - `bridge.py` the MCP server (localhost TCP); `mcp_shim.py` the stdio
    relay agy starts; `hagy_hook.py` agy's PreToolUse hook. The shim and
    hook are stdlib only and run under `python -I`: no plugin imports.
  - `models.py` (`agy models`), `usage.py` (`agy usage --json`).
- `tests/` offline tests; `tests/fake_agy.py` speaks ACP and starts the
  MCP server from mcp_config.json like agy does.
- `_bench/` live scripts (they spend Google quota).

## Invariants

- The plugin's gemini dir is `~/.gemini-hermes-agy-<auth>`, never agentry's
  dirs. Everything in it that the plugin writes (agent, hooks.json,
  mcp_config.json, a copy of hagy_hook.py) is rewritten at every start,
  atomically (temp file + `os.replace`), owner-only. From `~/.gemini` it only
  links agy's login file (Linux), never reads or changes anything there.
- Several Hermes processes may share the gemini dir. Writing
  mcp_config.json through agy's first tools/list stays under the start
  lock (a start without that list fails); each runtime has its own agy
  log file and its own bridge token file. hooks.json names the hook copy
  in the gemini dir, never a path inside one process' plugin copy.
- The bridge token is never in argv or in mcp_config.json: the shim gets
  the path of an owner-only file.
- A tools/call is routed only by agy's `_meta` conversation id, and only
  into a session whose turn is running. No fallback: refuse instead.
- agy silently falls back to its full default agent when the named agent
  is missing; every session/new checks agy's log and refuses on fallback.
  The refusal is latched and that agy is closed (the next request starts
  a new one).
- MCP tools go in mcp_config.json with `timeoutSeconds` and an eager
  entry per tool name. Not ACP `mcpServers` (3-minute cap).
- A held call is always answered: with Hermes' result, an error for a
  call Hermes dropped, or an error when the conversation is abandoned
  (history diverged, stream closed mid-turn, turn failed, or nobody came
  back for `HERMES_AGY_HELD_IDLE_S`, default 6 h). Abandoning also sends
  session/cancel.
- One request at a time per conversation key from lookup to prompt; a
  request in that stretch counts as busy for the restart decision.
- Conversations without a Hermes session id (key `anon:`) also compare
  assistant text before continuing a session: the key is only a hash of
  the first two messages.
- A failed, timed-out or abandoned turn marks its conversation broken;
  it is never continued.
- oauth mode strips `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `AGY_ADC_AUTH`
  from agy's environment. Never `agy -p /usage` (a model turn); use
  `agy usage --json`.
- Wire logs contain whole conversations: local only.

## Commands

```powershell
python -m unittest -v tests.test_client tests.test_usage
python _bench\live_loop.py
$env:HERMES_HOME="$PWD\_scratch\hermes-home"; .venv-hermes\Scripts\python.exe _bench\hermes_agent_run.py
```

Test machines (2026-12-06): Linux on a Raspberry Pi (aarch64) and macOS
on a Mac Studio (Byobu is the login shell; `ssh -T host cmd` skips it).
Their ssh addresses are in `CLAUDE.local.md` (not in git). Both have agy in `~/.local/bin`, uv in
`~/.uv-venv`, the repo in `~/hermes-agy` with `.venv-hermes`. On the Mac,
agy cannot reach the Keychain login over ssh: live runs go through
`_bench/mac_live.sh` started in Terminal.app.

Every Python script sets UTF-8 explicitly (stdout/stderr reconfigure,
`encoding="utf-8"` on every open/read_text/write_text/subprocess text).
Shell scripts stay LF (`.gitattributes`).
