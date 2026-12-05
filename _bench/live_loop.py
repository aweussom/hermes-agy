"""Live check against the real agy (oauth by default): a minimal stand-in
for Hermes' agent loop driving HermesAgyClient with three local tools.

  1. a task needing tool calls (read two files, add the numbers)
  2. a follow-up question in the same conversation
  3. with --slow: a tool that takes --slow seconds (past agy's 3-minute
     default for ACP-provided MCP servers)

Prints every step (finish reason, tool calls, tokens) and how many
session/prompt requests went to agy.

Usage (repo root): python _bench/live_loop.py [--model gemini-4-neon] [--slow 200]
"""
import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    _stream.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "agy_acp"
sys.path.insert(0, str(PLUGIN))
import client as C  # noqa: E402

SCRATCH = ROOT / "_scratch"
SANDBOX = Path(tempfile.gettempdir()) / "hermes-agy-live-sandbox"

TOOLS = [
    {"type": "function", "function": {
        "name": "read_file", "description": "Read a text file from the workspace.",
        "parameters": {"type": "object", "required": ["path"],
                       "properties": {"path": {"type": "string", "description": "file name"}}}}},
    {"type": "function", "function": {
        "name": "add_numbers", "description": "Add two numbers exactly.",
        "parameters": {"type": "object", "required": ["a", "b"],
                       "properties": {"a": {"type": "number"}, "b": {"type": "number"}}}}},
    {"type": "function", "function": {
        "name": "ask_operator", "description": "Ask the human operator a yes/no question and "
        "wait for the answer. Slow.",
        "parameters": {"type": "object", "required": ["question"],
                       "properties": {"question": {"type": "string"}}}}},
]


def run_tool(name, args, slow):
    if name == "read_file":
        p = SANDBOX / Path(str(args.get("path", ""))).name
        return p.read_text(encoding="utf-8") if p.is_file() else f"error: no file {p.name}"
    if name == "add_numbers":
        return str(args["a"] + args["b"])
    if name == "ask_operator":
        time.sleep(slow)
        return "The operator says: yes, approved (code OP-55)."
    return f"error: unknown tool {name}"


def loop(client, messages, model, effort, slow, label, max_steps=8):
    for step in range(max_steps):
        t0 = time.time()
        r = client.chat.completions.create(model=model, messages=messages, tools=TOOLS,
                                           _hagy_session_id="live-1", _hagy_effort=effort,
                                           timeout=900)
        msg, choice = r.choices[0].message, r.choices[0]
        calls = msg.tool_calls or []
        print(json.dumps({"case": label, "step": step, "s": round(time.time() - t0, 1),
                          "finish": choice.finish_reason,
                          "calls": [(c.function.name, c.function.arguments) for c in calls],
                          "text": (msg.content or "")[:300],
                          "in": r.usage.prompt_tokens, "out": r.usage.completion_tokens},
                         ensure_ascii=False), flush=True)
        messages.append({"role": "assistant", "content": msg.content or "",
                         "tool_calls": [{"id": c.id, "type": "function",
                                         "function": {"name": c.function.name,
                                                      "arguments": c.function.arguments}}
                                        for c in calls] or None})
        if not calls:
            return msg.content
        for c in calls:
            messages.append({"role": "tool", "tool_call_id": c.id,
                             "content": run_tool(c.function.name, json.loads(c.function.arguments),
                                                 slow)})
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="gemini-4-neon")
    ap.add_argument("--effort", default="low")
    ap.add_argument("--auth", default="oauth", choices=["oauth", "api-key"])
    ap.add_argument("--slow", type=float, default=0)
    ap.add_argument("--task", help="replace the default task prompt (follow-up skipped)")
    args = ap.parse_args()
    SCRATCH.mkdir(exist_ok=True)
    SANDBOX.mkdir(exist_ok=True)
    (SANDBOX / "a.txt").write_text("1234\n", encoding="utf-8")
    (SANDBOX / "b.txt").write_text("8766.5\n", encoding="utf-8")
    wire = SCRATCH / f"live-wire-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    engine = C.Engine(args.auth, runtime_kwargs={"wire_log": str(wire)})
    client = C.HermesAgyClient(engine=engine)
    messages = [{"role": "system", "content": "You are Hermes, a helpful agent. Use tools for "
                 "anything about files or arithmetic; never guess file contents."},
                {"role": "user", "content": "Read a.txt and b.txt, add the two numbers with "
                 "add_numbers, and tell me the sum."}]
    try:
        if args.task:
            messages[-1]["content"] = args.task
            loop(client, messages, args.model, args.effort, args.slow, "task")
            return
        loop(client, messages, args.model, args.effort, args.slow, "task")
        messages.append({"role": "user", "content": "Which file held the larger number? One line."})
        loop(client, messages, args.model, args.effort, args.slow, "follow-up")
        if args.slow:
            messages.append({"role": "user", "content": "Ask the operator whether to publish the "
                             "result, then tell me the answer including any code."})
            loop(client, messages, args.model, args.effort, args.slow, "slow tool")
    finally:
        engine.close()
    lines = wire.read_text(encoding="utf-8").splitlines()
    prompts = [json.loads(l.split(" ", 2)[2]) for l in lines if '"session/prompt"' in l
               and l.split(" ", 2)[1] == ">>"]
    print(json.dumps({"agy_session_prompts": len(prompts),
                      "sessions": len({p["params"]["sessionId"] for p in prompts}),
                      "prompt_chars": [sum(len(b.get("text", "")) for b in p["params"]["prompt"])
                                       for p in prompts], "wire": str(wire)}), flush=True)


if __name__ == "__main__":
    main()
