# Code review: security & stability (Kimi K3, 2026-12-06)

Scope: all of `agy_acp/` (~1,900 LOC). Focus: security and stability, not
maturity or deployment. The design is sound — bridge token gating,
fail-closed hook, defense-in-depth on `request_permission`, env stripping
in oauth mode, and the held-call invariant are all handled thoughtfully.
Findings ordered by severity.

## Security

### 1. Bridge token exposed via process argv — tool-call injection (medium-high)

`runtime.py` (`_write_mcp_config`) writes the bridge token into
`mcp_config.json` args, so it appears in the shim's command line. Any
local process can read it from `ps`/WMI, connect to the bridge, and —
while exactly one turn is active — inject a `tools/call` that Hermes will
execute as if the model asked for it. Fix: pass the token via stdin or an
env var instead of argv, and/or `chmod 600` the config file (it is written
with default perms).

### 2. `_channel_for` fails open on missing `_meta` (medium)

`runtime.py:599`: if agy stops sending `conversation_id` in `_meta` (a
silent agy behavior change), a call routes to *whichever* single turn is
active — cross-conversation tool injection with no error surfaced. The
live-check date in the comment is the only guard. Prefer failing closed
(answer with error + log) when the meta lookup misses, at least as an
opt-in strict mode.

### 3. Anonymous conversation keys collide (medium)

`client.py:597-601` (`conversation_key`): without `_hagy_session_id`, the
key is a hash of only the *first two* normalized messages. Two distinct
conversations starting with the same system prompt + greeting map to the
same agy session — history from one leaks into the other's context. In a
gateway/daemon scenario that is a real leak. Mix in a per-process random
salt for anon keys (loses continuation, which is safer than cross-talk),
or hash more of the history.

### 4. OAuth token copy gets default permissions (low)

`runtime.py:188`: the `shutil.copy2` fallback in `_share_login` duplicates
the login token into the plugin dir with umask-derived perms.
`os.chmod(dst, 0o600)` after copy — and likewise for the wire-log
`open()` (`runtime.py` `__init__`), which logs whole conversations.

## Stability

### 5. `AgyRuntime.__init__` leaks the bridge on launch failure

The bridge (listening socket + accept thread) is created before
`_launch`; if `_launch` raises (missing `GEMINI_API_KEY`, agy missing,
initialize timeout), `__init__` propagates and nothing closes the bridge.
Also, `resolve_agy()` returning bare `"agy"` yields a raw
`FileNotFoundError` rather than an actionable `AgyError`. Wrap everything
after bridge creation in try/except that calls `bridge.close()` (and
closes `_wire`), and raise
`AgyError("agy not found; install ... or set HERMES_AGY_COMMAND")`.

### 6. `HeldCall.answer` check-then-set race (low)

`runtime.py:77-81`: `answered` is checked and set without a lock; the
engine thread and a cancel/cleanup path can both pass the check and emit
two JSON-RPC replies with the same id. A one-lock guard around the flag
makes the "always answered exactly once" invariant actually hold.

### 7. `mcp_shim.py` newline translation on Windows

`mcp_shim.py:18`: stdout is reconfigured for encoding but not `newline`,
so on Windows text mode writes `\n` → `\r\n` toward agy. It apparently
works today, but it relies on agy tolerating `\r`. Set `newline=""` (and
on stdin too, so agy's `\r\n` is not silently rewritten) to make the
relay byte-faithful.

### 8. Minor

- `extra_env` is applied *after* the oauth env-strip (`runtime.py`
  `_launch`), so it can silently re-add `GEMINI_API_KEY` and move
  billing — worth a comment or a guard.
- The eviction loop in `_new_conv` (`client.py`) stops at the first busy
  conversation, so `convs` can exceed `MAX_CONVERSATIONS` if the oldest
  is permanently busy; scanning past busy entries would bound it.
- A dead agy is only noticed by in-flight `request()` callers after their
  full timeout — closing pending queues in `_reader`'s `finally` would
  fail them fast.

## Recommendation

Items 1–3 are the ones to fix before anything multi-user touches this;
5 and 6 are cheap correctness wins.
