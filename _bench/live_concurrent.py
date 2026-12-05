"""Live: two conversations at once through one agy process, each needing a
tool call with a conversation-specific answer. Checks that every held call
reaches the right conversation (MCP _meta conversation_id = ACP session id).

Usage (repo root): python _bench/live_concurrent.py
"""
import json
import sys
import threading
import time
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    _stream.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agy_acp"))
import client as C  # noqa: E402

TOOLS = [{"type": "function", "function": {
    "name": "lookup_code", "description": "Look up the secret code for a named person.",
    "parameters": {"type": "object", "required": ["person"],
                   "properties": {"person": {"type": "string"}}}}}]
CODES = {"alice": "ALPHA-7731", "bob": "BRAVO-2290"}


def converse(client, who, out):
    msgs = [{"role": "user", "content": f"Use lookup_code to find {who}'s secret code and "
             "reply with just the code."}]
    for _ in range(4):
        r = client.chat.completions.create(model="gemini-4-neon", messages=msgs, tools=TOOLS,
                                           _hagy_session_id=f"conc-{who}", _hagy_effort="low",
                                           timeout=300)
        m = r.choices[0].message
        calls = m.tool_calls or []
        msgs.append({"role": "assistant", "content": m.content or "", "tool_calls": [
            {"id": c.id, "type": "function",
             "function": {"name": c.function.name, "arguments": c.function.arguments}}
            for c in calls] or None})
        if not calls:
            out[who] = m.content
            return
        for c in calls:
            person = json.loads(c.function.arguments).get("person", "").strip().lower()
            time.sleep(2)              # keep both calls held at the same time
            msgs.append({"role": "tool", "tool_call_id": c.id,
                         "content": CODES.get(person, f"no code for {person}")})


def main():
    wire = ROOT / "_scratch" / f"live-conc-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    wire.parent.mkdir(exist_ok=True)
    engine = C.Engine("oauth", runtime_kwargs={"wire_log": str(wire)})
    client = C.HermesAgyClient(engine=engine)
    # Start agy with the tool once, so both threads share one process.
    client.chat.completions.create(model="gemini-4-neon", messages=[
        {"role": "user", "content": "Reply OK."}], tools=TOOLS, _hagy_session_id="warm", timeout=120)
    out = {}
    try:
        ts = [threading.Thread(target=converse, args=(client, w, out)) for w in CODES]
        for t in ts:
            t.start()
        for t in ts:
            t.join(600)
    finally:
        engine.close()
    ok = {w: CODES[w] in (out.get(w) or "") for w in CODES}
    print(json.dumps({"answers": out, "right_code": ok, "wire": str(wire)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
