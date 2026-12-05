# Working on hermes-agy

A Hermes model-provider plugin over one persistent `agy acp`. README.md
says how to use it; TODO.md and TODONT.md hold open work and dead ends
(read TODONT before proposing anything structural).

## Layout

- `agy_acp/` is the plugin as Hermes loads it (link this folder, never
  the repo root: Hermes fingerprints the whole plugin dir).
  - `__init__.py` profile (`agy-acp`): `create_client`, and
    `build_api_kwargs_extras` passing Hermes' `session_id` and effort as
    `_hagy_session_id` / `_hagy_effort` into `create()`.
  - `client.py` the OpenAI facade and the Engine (conversation ↔ agy
    session mapping, held calls, flattening).
  - `runtime.py` the agy process: ACP plumbing, lean agent, hook,
    mcp_config.json, model ids.
  - `bridge.py` the MCP server (localhost TCP); `mcp_shim.py` the stdio
    relay agy starts; `hagy_hook.py` agy's PreToolUse hook. The shim and
    hook are stdlib only and run under `python -I`: no plugin imports.
- `tests/` offline tests; `tests/fake_agy.py` speaks ACP and starts the
  MCP server from mcp_config.json like agy does.
- `_bench/` live scripts (they spend Google quota).

## Invariants

- The plugin's gemini dir is `~/.gemini-hermes-agy-<auth>`, never
  `~/.gemini` and never agentry's dirs. Everything in it that the plugin
  writes (agent, hooks.json, mcp_config.json) is rewritten at every start.
- agy silently falls back to its full default agent when the named agent
  is missing; every session/new checks agy's log and refuses on fallback.
- MCP tools go in mcp_config.json with `timeoutSeconds` and an eager
  entry per tool name. Not ACP `mcpServers` (3-minute cap).
- A held call is always answered: with Hermes' result, an error for a
  call Hermes dropped, or an error when the conversation is abandoned.
- oauth mode strips `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `AGY_ADC_AUTH`
  from agy's environment.
- Wire logs contain whole conversations: local only.

## Commands

```powershell
python -m unittest -v tests.test_client
python _bench\live_loop.py
$env:HERMES_HOME="$PWD\_scratch\hermes-home"; .venv-hermes\Scripts\python.exe _bench\hermes_agent_run.py
```

Every Python script sets UTF-8 explicitly (stdout/stderr reconfigure,
`encoding="utf-8"` on every open/read_text/write_text/subprocess text).
