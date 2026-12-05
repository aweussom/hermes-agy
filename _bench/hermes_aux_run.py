"""Live: Hermes' auxiliary path (title generation) through this plugin.

Aux calls come through `agent.auxiliary_client.call_llm`, not the agent
loop: no session id (so no `_hagy_session_id`), a 30 s default timeout,
`extra_body`, `max_tokens`, `reasoning_config={"enabled": False}`.

Run with the Hermes venv and a scratch HERMES_HOME (see hermes_agent_run.py):
  .venv-hermes\\Scripts\\python.exe _bench\\hermes_aux_run.py [--timeout 30]
"""
import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    _stream.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="gemini-4-neon")
    ap.add_argument("--timeout", type=float, default=30.0)
    ap.add_argument("--repeat", type=int, default=2)
    args = ap.parse_args()
    if not os.environ.get("HERMES_HOME"):
        sys.exit("set HERMES_HOME to a scratch Hermes home first")
    wire = ROOT / "_scratch" / f"hermes-aux-wire-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    os.environ["HERMES_AGY_WIRE_LOG"] = str(wire)
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr,
                        format="%(levelname)s %(name)s: %(message)s")

    from agent.title_generator import generate_title
    runtime = {"provider": "agy-acp", "model": args.model}
    messages = ["Help me split my Flask app's routes into blueprints without breaking the tests.",
                "Why does my PowerShell script print garbage for the euro sign?"]
    for i in range(args.repeat):
        msg = messages[i % len(messages)]
        failures = []
        t0 = time.time()
        title = generate_title(msg, timeout=args.timeout, main_runtime=runtime,
                               failure_callback=lambda e: failures.append(repr(e)))
        print(json.dumps({"message": msg[:50], "title": title, "s": round(time.time() - t0, 1),
                          "failures": failures}, ensure_ascii=False), flush=True)
    print(json.dumps({"wire": str(wire)}))


if __name__ == "__main__":
    main()
