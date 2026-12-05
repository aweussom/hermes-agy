"""Live check with real Hermes: its own AIAgent loop (run_agent.AIAgent),
provider agy-acp from this plugin, real Hermes tools, against the real agy.
Skips Hermes' CLI/gateway (heavy first-run setup) but not its agent loop:
system prompt, tool schemas, tool dispatch, approvals, message history.

Run with the Hermes venv, HERMES_HOME pointing at a scratch home whose
plugins/model-providers/agy-acp links to this repo:
  set HERMES_HOME=...\\_scratch\\hermes-home
  .venv-hermes\\Scripts\\python.exe _bench\\hermes_agent_run.py [--toolsets file] [--turns 2]
"""
import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    _stream.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
SANDBOX = Path(tempfile.gettempdir()) / "hermes-agy-live-sandbox"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="gemini-4-neon")
    ap.add_argument("--toolsets", default="file")
    ap.add_argument("--effort", default="low")
    ap.add_argument("--prompt", action="append")
    args = ap.parse_args()
    if not os.environ.get("HERMES_HOME"):
        sys.exit("set HERMES_HOME to a scratch Hermes home first")
    SANDBOX.mkdir(exist_ok=True)
    (SANDBOX / "a.txt").write_text("1234\n", encoding="utf-8")
    (SANDBOX / "b.txt").write_text("8766.5\n", encoding="utf-8")
    os.chdir(SANDBOX)
    wire = ROOT / "_scratch" / f"hermes-wire-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    os.environ["HERMES_AGY_WIRE_LOG"] = str(wire)

    from run_agent import AIAgent
    deltas = []
    agent = AIAgent(stream_delta_callback=lambda *a, **k: deltas.append(a),provider="agy-acp", model=args.model, api_mode="chat_completions",
                    enabled_toolsets=args.toolsets.split(","), quiet_mode=True,
                    skip_memory=True, skip_background_review=True, cwd=str(SANDBOX),
                    reasoning_config={"enabled": True, "effort": args.effort},
                    session_id="hagy-live-" + time.strftime("%H%M%S"))
    prompts = args.prompt or [
        "Read a.txt and b.txt in the current directory and tell me the sum of the two numbers.",
        "Now write that sum into a new file sum.txt, then confirm what you wrote.",
    ]
    history = None
    for p in prompts:
        t0 = time.time()
        res = agent.run_conversation(p, conversation_history=history)
        history = res.get("messages") or history
        tools_used = [tc["function"]["name"] for m in (res.get("messages") or [])
                      if m.get("role") == "assistant" for tc in (m.get("tool_calls") or [])]
        print(json.dumps({"prompt": p[:60], "s": round(time.time() - t0, 1),
                          "final": (res.get("final_response") or "")[:400],
                          "tools_so_far": tools_used, "stream_deltas": len(deltas), "failed": res.get("failed"),
                          "error": str(res.get("error") or "")[:300]}, ensure_ascii=False), flush=True)
    sumfile = SANDBOX / "sum.txt"
    print(json.dumps({"sum.txt": sumfile.read_text(encoding="utf-8") if sumfile.is_file() else None}))
    lines = wire.read_text(encoding="utf-8").splitlines() if wire.is_file() else []
    sent = [json.loads(l.split(" ", 2)[2]) for l in lines if l.split(" ", 2)[1] == ">>"]
    prompts_sent = [m for m in sent if m.get("method") == "session/prompt"]
    print(json.dumps({"agy_prompts": len(prompts_sent),
                      "sessions": len({m["params"]["sessionId"] for m in prompts_sent}),
                      "prompt_chars": [sum(len(b.get("text", "")) for b in m["params"]["prompt"])
                                       for m in prompts_sent],
                      "ends": [json.loads(l.split(" ", 2)[2]).get("result", {}).get("usage")
                               for l in lines if '"stopReason"' in l],
                      "wire": str(wire)}, ensure_ascii=False))
    try:
        agent.close()
    except Exception:
        pass
    # the plugin's atexit hook closes agy


if __name__ == "__main__":
    main()
