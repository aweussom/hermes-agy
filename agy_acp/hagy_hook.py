"""PreToolUse hook for the plugin's agy: allow Hermes' tools, deny the rest.

agy runs this for every tool call when it is registered in
<gemini-dir>/config/hooks.json (the runtime writes it at every start, into
the plugin's own gemini dir). The lean agent has no tools of its own; the
only calls it should make are Hermes' tools, which agy names
`mcp_<server>_<tool>` (server "h"). Hermes applies its own approval policy
to those after the round trip; this hook only keeps agy's built-in tools
shut. agy fails closed on a crash, a timeout or garbage output.

stdlib only, no plugin imports: it runs under `python -I`.

Usage (from hooks.json): python -I hagy_hook.py <prefix> <deny-log>
"""
import json
import sys
import time

prefix, deny_log = sys.argv[1], sys.argv[2]
call = json.loads(sys.stdin.read())
name = (call.get("toolCall") or {}).get("name") or ""
if name.startswith(prefix):
    print(json.dumps({"decision": "allow"}))
else:
    try:
        with open(deny_log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "tool": name}) + "\n")
    except OSError:
        pass
    print(json.dumps({"decision": "deny",
                      "reason": f"hermes-agy: {name or '?'} is not available; use only the "
                                "tools you were given"}))
