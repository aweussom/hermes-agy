# Security and stability review

**Fix the bridge credential and tool-call routing first.** The credential can be
visible to other local accounts, and a late tool call can be assigned to the
wrong Hermes conversation. The other findings concern concurrent session
creation, cancellation, and resource cleanup.

## Security

| Priority | Location | Finding and recommended fix |
| --- | --- | --- |
| High | `agy_acp\runtime.py:318-322` | The bridge token is written to `mcp_config.json` and passed on the shim's command line. On systems where other users can inspect process arguments, a private home directory does not protect it. Pass a path to a per-runtime secret file created with owner-only access, rather than passing the secret itself. |
| High | `agy_acp\runtime.py:590-599` | `_channel_for` accepts a session ID from any metadata field, even for an idle session. If nothing matches, it guesses the only active session. A late call from a closed chat can reach another chat that offers the same tool, with the result returned to the original caller. Require the exact `antigravity.google/conversation_id` field and an active matching turn; reject the call otherwise. |
| High | `agy_acp\runtime.py:446-455, 509-519` | Concurrent `session/new` requests share one fallback-log cursor. One check can consume both fallback warnings, leaving the other session to proceed with the default agent. Serialize the request and its log check together, not just access to the cursor. |
| Medium | `agy_acp\bridge.py:82-100` | Before authentication, each connection gets a thread and an unbounded line read. The socket timeout limits inactivity, not total handshake time or memory. Cap the token-line length, concurrent handshakes, and total handshake duration. |

## Stability

| Priority | Location | Finding and recommended fix |
| --- | --- | --- |
| High | `agy_acp\client.py:261-266, 395-400` | Closing an unsettled stream only marks the conversation broken. With the offline fake, `close()` returned with the turn still active and one MCP call awaiting a reply. If the chat never returns, it can also pin the oldest cache entry and prevent eviction of idle sessions behind it. Cancel the turn and release its pending calls on close; skip busy entries when evicting. |
| High | `agy_acp\client.py:390-394, 412-425, 452-454` | Two overlapping first requests for the same Hermes session opened two ACP sessions but retained only one mapping. If the overwritten session has a held call, its result can no longer be routed back to it. Reserve the key before opening the session and serialize creation and replacement per key. |
| Medium | `agy_acp\runtime.py:601-604`; `agy_acp\client.py:529-539, 554-562` | MCP cancellation sets a flag that dispatch never reads, so a withdrawn call can still be handed to Hermes. Separately, an ACP `stopReason: cancelled` produced `finish_reason="stop"` and left the conversation reusable. Suppress cancelled calls before handoff and treat a cancelled turn as interrupted, not successful. |
| Medium | `agy_acp\runtime.py:230-285, 611-625` | The bridge starts before credential validation and process launch, outside the cleanup handler. A missing API key left the bridge unclosed; each retry can allocate another listener and thread. Normal shutdown also leaves subprocess pipes unclosed. Give partial startup and normal shutdown one cleanup path that owns these resources. |
| Medium | `agy_acp\client.py:303-307, 526, 608, 627` | `create()` does synchronous work before returning its awaitable, and `__anext__()` calls a generator that waits on `queue.Queue`. A slow turn can stall unrelated async chats and cancellation on the same event loop. Offload both request setup and stream waits, or use Hermes' async wrapper rather than opting out. |
