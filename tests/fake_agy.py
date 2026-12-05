"""A fake `agy acp` for the offline tests: speaks just enough ACP, starts the
MCP server from <home>/<gemini-dir>/config/mcp_config.json like agy does,
and scripts the model from the prompt text:

  CALL <tool> <json args>   one line per tool call; all lines of one prompt
                            are dispatched in parallel, then the turn waits
                            for every result and reports "RESULT <tool>: <text>"
  anything else             answered "ECHO: <last line>"

Every prompt it receives is appended to $FAKE_AGY_LOG as JSON.
Usage: python fake_agy.py acp --gemini-dir <name> --agent <name> --log-file <path> ...
Home dir: $FAKE_AGY_HOME.
"""
import json
import os
import subprocess
import sys
import threading
import uuid
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    _stream.reconfigure(encoding="utf-8", errors="replace")
sys.stdin.reconfigure(encoding="utf-8", errors="replace")

args = sys.argv[1:]
opt = {args[i]: args[i + 1] for i in range(len(args) - 1) if args[i].startswith("--")}
home = Path(os.environ["FAKE_AGY_HOME"]) / opt["--gemini-dir"]
agent = opt.get("--agent", "")
agy_log = Path(opt["--log-file"])
prompt_log = os.environ.get("FAKE_AGY_LOG")
agy_log.parent.mkdir(parents=True, exist_ok=True)
with open(agy_log, "a", encoding="utf-8") as f:
    f.write("I fake agy starting\n")

out_lock = threading.Lock()


def send(msg):
    with out_lock:
        sys.stdout.write(json.dumps(msg) + "\n")
        sys.stdout.flush()


# -- the MCP side --

cfg = json.loads((home / "config" / "mcp_config.json").read_text(encoding="utf-8"))
server_name, entry = next(iter(cfg["mcpServers"].items()))
eager = set((entry.get("tools") or {}).keys())
mcp = subprocess.Popen([entry["command"], *entry.get("args", [])], stdin=subprocess.PIPE,
                       stdout=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)
mcp_lock = threading.Lock()
mcp_waiters = {}
mcp_next = [100]
listed = set()


def mcp_send(msg):
    with mcp_lock:
        mcp.stdin.write(json.dumps(msg) + "\n")
        mcp.stdin.flush()


def mcp_request(method, params):
    with mcp_lock:
        mcp_next[0] += 1
        mid = mcp_next[0]
    ev = threading.Event()
    mcp_waiters[mid] = [ev, None]
    mcp_send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
    return mid, ev


def mcp_wait(mid, ev, timeout=None):
    ev.wait(timeout)
    return mcp_waiters.pop(mid, [None, None])[1]


def refresh_tools():
    mid, ev = mcp_request("tools/list", {})
    res = mcp_wait(mid, ev, 10) or {}
    listed.clear()
    listed.update(t["name"] for t in (res.get("result") or {}).get("tools", []))


def mcp_reader():
    for line in mcp.stdout:
        msg = json.loads(line)
        if "id" in msg and msg["id"] in mcp_waiters:
            mcp_waiters[msg["id"]][1] = msg
            mcp_waiters[msg["id"]][0].set()
        elif msg.get("method") == "notifications/tools/list_changed":
            threading.Thread(target=refresh_tools, daemon=True).start()


threading.Thread(target=mcp_reader, daemon=True).start()
mid, ev = mcp_request("initialize", {"protocolVersion": "2025-11-25", "capabilities": {}})
mcp_wait(mid, ev, 10)
mcp_send({"jsonrpc": "2.0", "method": "notifications/initialized"})
refresh_tools()

# -- the ACP side --

perm_waiters = {}
turns = {}            # sessionId -> {"cancel": Event, "calls": [mcp ids]}
MODELS = {"availableModels": [{"modelId": "fake-pro-low", "name": "Fake Pro (low)"},
                              {"modelId": "fake-pro-high", "name": "Fake Pro (high)"}],
          "currentModelId": "fake-pro-low"}


def update(sid, upd):
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": upd}})


def run_prompt(msg_id, sid, blocks):
    text = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    if prompt_log:
        with open(prompt_log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"sid": sid, "text": text,
                                "images": sum(b.get("type") == "image" for b in blocks)}) + "\n")
    turn = turns[sid] = {"cancel": threading.Event(), "calls": []}
    calls = [ln.split(" ", 2) for ln in text.splitlines() if ln.startswith("CALL ")]
    if not calls:
        last = [ln for ln in text.splitlines() if ln.strip()][-1:] or [""]
        update(sid, {"sessionUpdate": "agent_message_chunk",
                     "content": {"type": "text", "text": f"ECHO: {last[0]}"}})
        send({"jsonrpc": "2.0", "id": msg_id, "result": {"stopReason": "end_turn",
              "usage": {"inputTokens": len(text), "outputTokens": 3}}})
        return
    pending = []
    for _, tool, raw in [(c + ["{}"])[:3] for c in calls]:
        if tool not in listed or tool not in eager:
            update(sid, {"sessionUpdate": "agent_message_chunk",
                         "content": {"type": "text", "text": f"NO TOOL {tool}\n"}})
            continue
        tcid = "call_" + uuid.uuid4().hex[:8]
        name = f"mcp_{server_name}_{tool}"
        tc = {"toolCallId": tcid, "name": name, "title": f"Run {name}", "status": "pending"}
        update(sid, dict(tc, sessionUpdate="tool_call", status="in_progress"))
        perm_id = "perm-" + tcid
        perm_waiters[perm_id] = [threading.Event(), None]
        send({"jsonrpc": "2.0", "id": perm_id, "method": "session/request_permission",
              "params": {"sessionId": sid, "toolCall": dict(tc, sessionUpdate="tool_call"),
                         "options": [{"optionId": "allow"}, {"optionId": "deny"}]}})
        perm_waiters[perm_id][0].wait(10)
        outcome = (perm_waiters.pop(perm_id)[1] or {}).get("outcome") or {}
        if outcome.get("optionId") != "allow":
            update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tcid, "status": "failed"})
            continue
        mid, ev = mcp_request("tools/call", {"name": tool, "arguments": json.loads(raw),
                                             "_meta": {"antigravity.google/conversation_id": sid}})
        turn["calls"].append(mid)
        pending.append((tool, tcid, mid, ev))
    for tool, tcid, mid, ev in pending:
        while not ev.wait(0.1):
            if turn["cancel"].is_set():
                for _, _, m, _ in pending:
                    mcp_send({"jsonrpc": "2.0", "method": "notifications/cancelled",
                              "params": {"requestId": m}})
                send({"jsonrpc": "2.0", "id": msg_id, "result": {"stopReason": "cancelled"}})
                return
        res = (mcp_wait(mid, ev) or {}).get("result") or {}
        body = "".join(c.get("text", "") for c in res.get("content", []))
        flag = "ERROR " if res.get("isError") else ""
        update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tcid, "status": "completed"})
        update(sid, {"sessionUpdate": "agent_message_chunk",
                     "content": {"type": "text", "text": f"RESULT {tool}: {flag}{body}\n"}})
    send({"jsonrpc": "2.0", "id": msg_id, "result": {"stopReason": "end_turn",
          "usage": {"inputTokens": len(text), "outputTokens": 5}}})


for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method is None and mid in perm_waiters:
        perm_waiters[mid][1] = msg.get("result")
        perm_waiters[mid][0].set()
    elif method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "agentInfo": {"name": "Fake agy", "version": "0.0.1"},
            "agentCapabilities": {"promptCapabilities": {"image": True}}}})
    elif method == "authenticate":
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif method == "session/new":
        if not (home / "agents" / f"{agent}.md").is_file():
            with open(agy_log, "a", encoding="utf-8") as f:
                f.write(f'W Agent "{agent}" not found, falling back to default\n')
        send({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": str(uuid.uuid4()),
                                                     "models": MODELS}})
    elif method == "session/set_model":
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif method == "session/close":
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif method == "session/prompt":
        threading.Thread(target=run_prompt, args=(mid, params["sessionId"], params["prompt"]),
                         daemon=True).start()
    elif method == "session/cancel":
        t = turns.get(params.get("sessionId"))
        if t:
            t["cancel"].set()
    elif mid is not None:
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": method}})
mcp.terminate()
