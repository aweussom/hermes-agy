# TODO

## Open

- [ ] Stream text as it arrives. `create(stream=True)` currently returns
      the finished completion as two chunks (like Hermes' own ACPClient);
      Hermes shows nothing until the step ends.
- [ ] Per-step usage. agy reports usage only when its turn ends, so the
      completions that hand back tool calls report 0 tokens and the final
      one reports the whole turn. Hermes' per-step accounting is off;
      totals are right.
- [ ] `background` per tool in mcp_config.json (`tools.<name>:
      {eager, background}`). agy ran the three calls of one model step one
      after another with real Hermes (terminal, terminal, read_file:
      each announced only after the previous completed), while the
      agentry probe on 2026-12-05 saw four calls dispatched within a
      second. Does `background: true` let agy run them concurrently, and
      what else does it change?
- [ ] Model list: `fetch_models`/`discover_models` from a live
      session/new instead of the static FALLBACK_MODELS.
- [ ] `/usage` in Hermes: `fetch_account_usage` from `agy usage --json`
      (agentry's parser; never `agy -p /usage`, which is a model turn).
- [ ] Does a tool the server stops listing disappear for the model? Not
      probed; the plugin offers the union of every request's tools, so a
      call to a tool the current request did not offer would currently
      reach Hermes. Refuse it in `_on_call` against the requesting
      conversation's tool set.
- [ ] Images out: agy's `generate_image` is not offered (the lean agent
      has `tools: []`). Hermes has its own image tools; nothing to do
      unless those prove worse.
- [ ] Hermes auxiliary calls (titles, compression) open their own agy
      session each (no session id, keyed by a hash). Check how many there
      are in a long session; maybe route them to a cheaper model.
- [ ] Hermes CLI/gateway path: `hermes chat -q` hung (first-run default
      plugin install, then the gateway); the plugin was only exercised
      through `run_agent.AIAgent`. Try a configured Hermes home.
- [ ] Linux/macOS run (paths, `python -I`, process shutdown).

## Done

- [x] Prototype (2026-12-05/06): runtime, MCP bridge + shim, hook,
      conversation engine, profile; 18 offline tests against a fake agy;
      live runs against agy (oauth, gemini-4-neon low) with a minimal loop
      (`_bench/live_loop.py`: 4 Hermes steps = 1 agy prompt; a 200 s tool
      call held and answered) and with real Hermes AIAgent
      (`_bench/hermes_agent_run.py`: file and terminal tools, follow-up
      in the same session).
