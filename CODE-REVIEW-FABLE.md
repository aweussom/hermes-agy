# Code review (Claude Fable 5.2, 2026-12-06)

Scope: security and stability, at commit `f866b13`. Not maturity or
deployment; the project is a few hours old.

Read line by line: all of `agy_acp/` and `tests/fake_agy.py`. The tests
were run (30 pass on Windows, Python 3.12) and skimmed by name. The
`_bench/` scripts were not reviewed.

Nothing here is a bug on the normal path. The findings are about
abandoned conversations, several Hermes processes sharing the gemini dir,
and agy behaving differently than observed. Nothing was changed.

## Security

### S1. A tool call from an unknown session is routed to "the only active turn"

`runtime.py:598` (`_channel_for`).

TODO.md records that the MCP `_meta` conversation id equals the ACP
session id. So the fallback only fires for a call from a session this
runtime does not know. It then hands that call to an unrelated
conversation, and Hermes runs it there (subject to Hermes' own approval
policy).

Fix: remove the fallback and refuse the call. The fake agy already sends
the `_meta` id, so the tests do not need it.

### S2. The lean-agent check is edge-triggered and unsynchronised

`runtime.py:446` (`_check_agent_loaded`).

- If agy logs the fallback once per process rather than per
  `session/new`, the first session refuses, the read position moves past
  the mark, and every later session is served on agy's full default agent
  with its own tools described to the model. The fake agy logs it per
  session, so the tests cannot tell which is true. The hook still denies
  agy's built-in tools, so this is a prompt and cost leak more than a
  tool escape.
- Two concurrent `open_session` calls both read the same chunk and both
  advance `_agy_log_pos`, which can skip later log text.

Fix: latch a flag once the mark is seen (and refuse from then on); take a
lock around the read.

### S3. The start lock is released after 5 s when there are no eager tools

`runtime.py:290`.

`wait_listed(5)` is best effort and its result is ignored. On a slow
start (the Pi took 60 s cold), another process can rewrite
`mcp_config.json` before this agy has read it. That agy then connects to
the other process' bridge, which is what the lock exists to prevent.
Combined with S1, its calls can land in the other process' live turn.

Fix: hold the lock until the shim has connected (`bridge.connected`), or
fail the start if it never does.

### S4. The bridge token is on the shim's command line and in a default-permission file

`runtime.py:318`.

On a shared Linux host any local user can read the token from the process
list (or from `mcp_config.json`, written with the default umask), connect
to the bridge and send `tools/call`. With S1's fallback that reaches a
live Hermes turn. Harmless on a single-user machine.

Fix: `chmod 600` on the config; pass the token in the server entry's
environment instead of argv if agy's config supports `env`.

### S5. Permission option ids are hardcoded

`runtime.py:419`.

`"allow"` and `"deny"` are sent as observed, not chosen from the
request's `options`. An agy update that renames them would probably fail
closed, but nothing would say why. Low.

### Checked and dropped

`hagy_hook.py` is the one script that does not reconfigure stdin, so I
suspected it would crash (and so deny) on non-ASCII tool arguments on
Windows. It does not: stdin there uses `surrogateescape`, and a probe
with curly quotes in the arguments returned "allow". Not a finding.

## Stability

### T1. An abandoned conversation never expires, and one is enough to jam the engine

`client.py:358`, `client.py:397`, `client.py:314`.

A held call is only answered "abandoned" when the same key comes back
with a diverged history. If Hermes never returns for that key (user quits
mid-tool, or the session is discarded after an interrupt), the call is
held forever, because `timeoutSeconds` is -1. Then:

- The LRU loop does `break` on the oldest entry if it is held or active,
  so eviction stops for every conversation and `convs` grows without
  bound.
- `_runtime_for` sees `busy` forever, so a new tool name never triggers
  the restart; the tool stays unavailable until the process ends.
- `TurnStream.close()` marks the conversation broken but sends no
  `session/cancel`, so agy keeps generating on quota until the key comes
  back.

This breaks the invariant "a held call is always answered" for the case
where nobody comes back, and it accumulates in the long-lived gateway
daemon.

Fix: cancel on stream close; skip busy entries in the LRU instead of
stopping at them; give held calls an idle expiry.

### T2. Restart race

`client.py:358`.

A request between `_runtime_for` and `rt.prompt` (for example inside a
90 s `session/new`) is not counted as busy. A concurrent request with a
new tool name can restart agy under it; the first request fails.

### T3. Pending requests are not failed when agy exits

`runtime.py:397`.

Only active turns get the "agy exited" event. A `session/new` or
`set_model` in flight waits its full timeout (up to 90 s).

### T4. The bridge leaks on a failed start

`runtime.py:230`, `runtime.py:263`.

The missing-`GEMINI_API_KEY` check, a start-lock timeout and a write
error all raise before the `try` that closes the bridge. Every retried
request leaves a listening socket and an accept thread.

### T5. Shared files are written non-atomically

`runtime.py:301`, `runtime.py:313`.

Another process' running agy can read a truncated agent file or
`hooks.json` while a second process starts. `hooks.json` also carries
per-process paths (the gateway runs a staged copy of the plugin), so the
last starter wins for everyone; if that copy is later removed, the hook
fails and agy denies every tool call.

Fix: write to a temp file and `os.replace`.

### T6. One malformed MCP message kills the connection

`bridge.py:128`.

A JSON value that is not an object raises `AttributeError` in `_handle`;
`_serve` only catches `OSError`, so the connection thread dies and every
held call on it is lost.

### T7. A steering message can be lost

`client.py:471`.

The user text rides the last held call's result. If Hermes dropped that
call, the text is discarded.

### T8. `stopReason` is ignored

`client.py:561`.

A cancelled, refused or max-token turn is returned as a normal `stop`,
possibly with empty text.

### T9. `__anext__` blocks the event loop

`client.py:303`.

It calls the blocking generator directly, for the whole wait between
chunks, if Hermes ever iterates the stream on its async path.

## Outside the focus

- `client.py:519`: the 0.8 s quiet window is added to every tool step,
  but README says real agy runs calls serially, so it never batches
  anything in practice.
- Dead state: `HeldCall.cancelled`, `rt.held` / `release` / `_on_cancel`
  (nothing reads the flag), `rt.image_input` (recorded, never checked).

## Suggested order

S1, T1, S2, then S3. Each can be tested against the fake agy.
