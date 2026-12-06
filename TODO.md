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
- [ ] Android: an old Samsung phone with DeX as a pocket Hermes box. agy's
      install.sh ships a Bionic build for Termux; a proot distro inside
      Termux gets the regular Linux arm64 build. Try proot first (Hermes'
      wheels install as on the Pi; plain Termux would compile pydantic-core
      and friends). Watch Android's phantom process killer (12+; kills
      agy/shim/gateway children; developer option on 14+, adb on 12-13),
      termux-wake-lock and battery optimisation. Needs: model and Android
      version, Termux with sshd.

- [ ] Async path: `create()` still does its setup (session/new, prompt)
      synchronously before returning its awaitable; only the stream's
      `__anext__` waits in a thread. Needs a look at how Hermes calls it
      with HERMES_SKIP_ASYNC_WRAP before changing.
- [ ] Bridge token files of a crashed process stay in the gemini dir
      (`config/hermes-agy-bridge-<pid>-<n>.token`, dead tokens). Not
      removed by age: a long-running gateway's file is old and in use.

## Done

- [x] Code review fixes (2026-12-06; three reviews, CODE-REVIEW-*.md,
      checked against the code by a fourth model). Routing by agy's
      `_meta` key into running turns only; anon conversations compare
      assistant text; abandoned turns cancelled, their calls answered,
      idle expiry for held calls, LRU skips busy entries; per-key
      serialisation and the restart race; start lock held until agy
      lists (also with no tools); atomic owner-only writes, hook copied
      into the gemini dir, token file instead of argv; latched fallback
      check; one cleanup path for a failed start; pending requests fail
      when agy exits; bridge survives non-message JSON and bounds its
      handshake; stopReason mapped, cancelled calls not handed over.
      44 offline tests; live loop and aux run on Windows as before
      (4 steps = 1 prompt, 44-char follow-up). Rerun the same day on
      the Pi (44 tests, live loop: 4 steps = 1 prompt, 44-char
      follow-up) and the Mac (44 tests with the venv's Python 3.14; the
      system 3.9 cannot run the tests; `mac_live.sh` in Terminal.app:
      live loop, real Hermes AIAgent 5,965 then 72 chars in 1 session,
      CLI oneshot and --resume in the same session). The Pi
      run found a bug the new test for a failed start caught: on Linux
      `close()` does not wake a thread blocked in `accept()`, so a
      closed bridge kept listening. Sockets are now shut down before
      they are closed.

- [x] macOS (2026-12-06, Mac Studio arm64, macOS 27.2, agy 1.5.25 from
      install.sh, Hermes venv with uv's Python 3.14; the system Python is
      3.9): 30 offline tests pass. The login is in the Keychain (service
      `gemini`, account `antigravity`), no file, and the plugin's own
      gemini dir reaches it as on Windows. Over ssh it does not: ssh gets
      its own security session with the login keychain locked ("User
      interaction is not allowed"), so agy says "Please sign in" there;
      a tmux server not started from the GUI session is no better. Run
      in Terminal.app (`_bench/mac_live.sh`): live loop as elsewhere (4
      steps = 1 prompt, 44-char follow-up), real Hermes AIAgent (5,965
      then 72 chars in 1 session), `hermes chat --oneshot` and `--resume`
      in the same agy conversation (log: 1 session/new, 2 messages).
      Hermes starts its gateway through osascript; with that gateway
      running in the GUI session, a CLI call over ssh worked (it is the
      gateway that talks to agy).
- [x] Linux (2026-12-06, Raspberry Pi 4, Debian 13 aarch64, Python 3.13,
      agy 1.5.25 from install.sh, which ships arm64 and musl builds): 30
      offline tests pass (first run of the fcntl start lock); live loop
      as on Windows (4 Hermes steps = 1 agy prompt, 44-char follow-up).
      Found: on Linux agy's oauth login is a file,
      `~/.gemini/antigravity-cli/antigravity-oauth-token`, not the keyring,
      so the plugin's own gemini dir had no login (agy acp: "No browser is
      available here"). The runtime now links that file into its gemini dir
      at start (symlink, else hardlink, else copy; both names agy has used),
      never reading it. Headless login: `ssh -t host 'agy -p "Reply with
      exactly: OK"'` and paste the code back.
      Real Hermes on the Pi (`uv sync --frozen`, Python 3.14, 15 s):
      AIAgent with file+terminal tools, 2 prompts in 1 agy session (5,975
      then 72 chars, cache reads 2,735 and 6,351 tokens); `hermes chat -Q
      --oneshot -q ...` 60 s cold (gateway start on a Pi), and `--resume`
      in a new CLI call 13 s, landing in the same agy conversation (agy's
      log: one session/new, two user messages).
- [x] Auxiliary calls and several processes (2026-12-06,
      `_bench/hermes_aux_run.py`): Hermes' title generation through
      `call_llm` works (provider agy-acp, no session id, 30 s timeout):
      6.6 s with agy's start, 3.3 s warm, ~740 input tokens each.
      `reasoning_config={"enabled": False}` still cost ~200 thought tokens:
      agy has no effort below low. The run found a bug: with the gateway's
      agy running, a second process failed on the shared log file
      (WinError 32). Now each runtime has its own log
      (`hermes-agy-acp-<pid>-<n>.log`, day-old ones removed) and a file
      lock in the gemini dir spans writing mcp_config.json until agy has
      listed the tools, so one process' agy cannot read another's bridge
      port and token. Compression (`_bench/hermes_compress_run.py`, task
      "compression", whose timeout is 120 s or more): 42k chars = 12.6k
      tokens in 8 s, and the summary kept a fact buried mid-history. Aux
      sessions stay in agy until the conversation LRU (24) drops them.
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
