**Ranking: 1. Claude Fable 5.2, 2. Astra (close second, highest signal per word), 3. Kimi K3 (noticeably shallower, though it earned its keep with one catch both others missed).** Since I don't have `agy_acp/`'s source in front of me, I'm grading these against the architecture in your README, cross-review corroboration, threat-model calibration, and whether each reviewer actually tested its claims rather than skimming statically.

| Reviewer | Verification style | Standout unique catches | Notable misses | Scope discipline |
| --- | --- | --- | --- | --- |
| **Claude Fable 5.2** | Read full tree, ran 30 tests on Windows, probed a suspected bug to falsify it | 5 s `wait_listed` lock timeout on slow starts (S3); staged `hooks.json` clobber + non-atomic writes (T5); restart race during `session/new` (T2); non-dict JSON killing bridge (T6) | Anonymous `conversation_key` collision; overlapping first-request race per session | Excellent

 |
| **Astra** | Actively reproduced failures against the offline fake (`close()`, duplicate first requests, missing key, `stopReason`) | Overlapping first requests for the same Hermes session orphaning held calls; pre-auth unbounded handshake read/threads in `bridge.py`; `_channel_for` accepting *any* metadata field on *idle* sessions | Multi-process shared-dir races (5 s lock, `hooks.json` clobber); restart race; dead-agy 90 s hang; anon key collision | Excellent

 |
| **Kimi K3** | Static read only (no tests or repros mentioned) | Anonymous `conversation_key` hashing only first 2 messages (#3); `HeldCall.answer` lock race (#6); OAuth copy & wire-log perms (#4); Windows `\r\n` shim relay (#7); `extra_env` ordering | Lean-agent log race; 5 s start lock; abandoned-turn / `close()` deadlock cascade; restart race; `hooks.json` clobber; `stopReason` & cancel dead state; async loop blocking | Good, minor usability drift (`FileNotFoundError` wording)

 |

---

## Claude Fable 5.2 — Best architectural eye and calibration

Fable read the system as a multi-process daemon instead of isolated functions, which is why it caught the ugliest failures your README's design creates.

* **Multi-process landmines nobody else saw:** Connecting `wait_listed(5)` releasing the startup lock to a 60-second Raspberry Pi cold start (S3) directly breaks the isolation guarantee your README relies on to keep two Hermes processes from cross-wiring each other's bridges. Spotting that Hermes's staged plugin copies overwrite a shared `hooks.json` with per-process paths—so removing one staged copy causes agy to deny every tool call globally (T5)—is another top-tier catch.
* **Best root-cause synthesis on T1:** All three noticed the LRU `break` on busy entries, and Astra noticed `close()` leaving a turn active, but Fable connected the entire chain: `timeoutSeconds: -1` plus an abandoned turn means a held call waits forever, which freezes LRU eviction, permanently blocks `_runtime_for` from restarting for new tools, *and* lets agy keep burning quota.
* **Honest threat calibration:** Explicitly down-scoping S4 as harmless on a single-user box and S2 as a prompt/cost leak rather than a tool escape (because `hagy_hook.py` still denies built-ins) shows real judgment rather than severity inflation.
* **Epistemic discipline:** The *"Checked and dropped"* note—suspecting a Windows stdin encoding crash in `hagy_hook.py`, probing it with curly quotes, observing `"allow"`, and dropping it—is the exact kind of anti-hallucination behavior you want in a code review.



---

## Astra — Highest precision and best empirical habits

Astra is shorter than Fable, has zero fluff, and quietly did the most impressive thing an automated reviewer can do: **it verified its own bug reports by running them**.

* **Repro-backed findings:** Its wording ("With the offline fake, `close()` returned with the turn still active...", "Two overlapping first requests... opened two ACP sessions", "A missing API key left the bridge unclosed", "`stopReason: cancelled` produced `finish_reason='stop'`") shows it didn't just hypothesize—it triggered the failure states.
* **Sharper fixes on shared findings:** Where Fable and Kimi suggest passing the bridge token via an environment variable, Astra suggests passing a path to an owner-only per-runtime secret file (cleaner if `agy`'s config doesn't support `env` or leaks env vars). On `_channel_for`, Astra also caught a wider match surface than the others: accepting a session ID from *any* metadata field, including for *idle* sessions.
* **Real unique concurrency catch:** Two overlapping first requests for the same Hermes session opening two ACP sessions and overwriting the map entry (orphaning any held call on the overwritten session) is a genuine gateway bug neither Fable nor Kimi caught.
* **Where it fell short of Fable:** It stayed mostly inside single-process execution paths and missed the cross-process shared-`~/.gemini-hermes-agy-oauth` hazards (S3, T5), the `session/new` restart race (T2), and the bridge thread crashing on non-object JSON (T6).



---

## Kimi K3 — Shallow overall, saved by one sharp security catch

If you had only run Kimi K3, you would have walked away thinking the codebase was far closer to rock-solid than it actually is.

* **The one catch that justifies running it:** Finding #3 (`conversation_key` hashing only the first two normalized messages when `_hagy_session_id` is absent) is a real cross-conversation context leak in a gateway daemon—two anonymous chats sharing the same system prompt and "Hi" collide onto one agy session. Neither Fable nor Astra spotted it.
* **Solid low-level hygiene catches:** `HeldCall.answer` lacking a lock (#6), `shutil.copy2` OAuth login copies and wire logs getting default umask permissions (#4), Windows `\r\n` newline translation in `mcp_shim.py` (#7), and `extra_env` running after OAuth env-stripping (#8) are all cheap, concrete wins.
* **Weak prioritization and missed systemic failures:** Burying unbounded LRU growth and 90-second dead-agy hangs under "Minor" while elevating missing `FileNotFoundError` polish alongside a socket leak is inverted. Recommending fail-closed routing on `_channel_for` *"at least as an opt-in strict mode"* is also too timid—cross-conversation tool routing should never fail open by default.



---

## Combined action list (if you fix these before trusting it in the gateway)

1. **Close cross-conversation routing and collisions:** Strip the "only active turn" fallback in `_channel_for` and require exact `antigravity.google/conversation_id` on an active turn; verify Kimi's anonymous `conversation_key` collision and salt or hash full history if real.


2. **Stop abandoned turns from wedging the daemon:** Send `session/cancel` on `TurnStream.close()`, release pending held calls, skip busy entries during LRU eviction instead of `break`ing, and add an idle expiry on held calls.


3. **Fix the startup & multi-process races:** Hold the gemini-dir start lock until the shim actually connects rather than timing out at 5 s; write shared config/hook files atomically (`os.replace`) and check the staged `hooks.json` path problem; serialize per-key first-session creation and the lean-agent log check (with a latch); protect the bridge startup + shutdown under one cleanup path.


4. **Lock down local credentials:** Stop passing the bridge token in `mcp_config.json` argv (use an owner-only secret file or `env`), and `chmod 600` the config, copied Linux OAuth token, and wire log.


5. **Cheap correctness sweep:** Fail pending `request()` queues when agy exits, guard `_handle` against non-dict JSON, lock `HeldCall.answer`, wire up `stopReason` and `HeldCall.cancelled`, and offload blocking `create()`/`__anext__()` waits if Hermes uses the async path.



Curious—having actually read your own `agy_acp/` code, did any of the three hallucinate a bug that isn't there (especially Kimi's #3 anonymous key collision or Astra's idle-session `_meta` claim)?