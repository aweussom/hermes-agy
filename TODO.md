# TODO

## Open

- [ ] Per-step usage. agy reports usage only when its turn ends, so the
      completions that hand back tool calls report 0 tokens and the final
      one reports the whole turn. Hermes' per-step accounting is off;
      totals are right.
- [ ] Does a tool the server stops listing disappear for the model? Not
      probed. Calls to a tool the current request did not offer are
      refused before they reach Hermes (2026-12-06), so this is about the
      model wasting a step, not safety.
- [ ] Images out: agy's `generate_image` is not offered (the lean agent
      has `tools: []`). Hermes has its own image tools; nothing to do
      unless those prove worse.
- [ ] Hermes auxiliary calls (titles, compression) open their own agy
      session each (no session id, keyed by a hash). Check how many there
      are in a long session; maybe route them to a cheaper model.
- [ ] Linux/macOS run (paths, `python -I`, process shutdown).

## Done

- [x] Prototype (2026-12-05/06): runtime, MCP bridge + shim, hook,
      conversation engine, profile; 18 offline tests against a fake agy;
      live runs against agy (oauth, gemini-4-neon low) with a minimal loop
      (`_bench/live_loop.py`: 4 Hermes steps = 1 agy prompt; a 200 s tool
      call held and answered) and with real Hermes AIAgent
      (`_bench/hermes_agent_run.py`: file and terminal tools, follow-up
      in the same session).
- [x] Streaming (2026-12-06): `create(stream=True)` returns a TurnStream
      yielding text and reasoning deltas as agy sends them, then the tool
      calls and usage; sync and async iteration. Hermes streams from an
      external-process provider only when the profile sets
      `supports_streaming=True` (`agent/turn_api_call.py` `_should_stream`).
      Real Hermes: stream callback got the deltas.
- [x] `/usage` (2026-12-06): `fetch_account_usage` from `agy usage --json`
      (oauth only), windows scoped per model family. Checked through
      Hermes' `get_provider_profile("agy-acp")`.
- [x] Live model list (2026-12-06): `discover_models`/`fetch_models` from
      `agy models`, folded to base models with their effort levels.
- [x] Concurrent conversations live (2026-12-06, `_bench/live_concurrent.py`):
      two conversations held tool calls at the same time through one agy
      and each got its own answer. MCP `_meta`
      `antigravity.google/conversation_id` equals the ACP session id.
- [x] Hermes CLI (2026-12-06): `hermes chat -Q --oneshot` works; the
      gateway daemon hosts the plugin (a staged copy under
      `$HERMES_HOME/runtime/provider-plugins/`) and keeps agy alive, so
      `--resume` in a new CLI call continued the same agy session.
