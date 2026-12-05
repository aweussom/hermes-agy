r"""Live: a compression-sized aux call (task "compression", ~60k chars)
through Hermes' call_llm and this plugin. Measures time and tokens; the
summary must name a fact buried in the middle.

  .venv-hermes\Scripts\python.exe _bench\hermes_compress_run.py
"""
import json
import os
import sys
import time
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    _stream.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent


def main():
    if not os.environ.get("HERMES_HOME"):
        sys.exit("set HERMES_HOME to a scratch Hermes home first")
    wire = ROOT / "_scratch" / f"hermes-compress-wire-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    os.environ["HERMES_AGY_WIRE_LOG"] = str(wire)
    from agent.auxiliary_client import call_llm
    turns = []
    for i in range(120):
        turns.append(f"[user] Step {i}: please check module_{i}.py for unused imports.\n"
                     f"[assistant] Checked module_{i}.py: removed {i % 4} unused imports, "
                     "tests still pass, nothing else changed in that file.\n")
    turns.insert(60, "[user] Remember: the release codename is HALIBUT-42.\n[assistant] Noted.\n")
    body = "".join(turns) * 2
    t0 = time.time()
    r = call_llm(task="compression",
                 main_runtime={"provider": "agy-acp", "model": "gemini-4-neon"},
                 messages=[{"role": "system", "content": "Summarize the conversation for a handoff. "
                            "Keep every fact the user asked to remember."},
                           {"role": "user", "content": body}])
    text = r.choices[0].message.content or ""
    print(json.dumps({"chars_in": len(body), "s": round(time.time() - t0, 1),
                      "codename_kept": "HALIBUT-42" in text, "summary_chars": len(text),
                      "usage": getattr(r, "usage", None) and vars(r.usage) if hasattr(r.usage, "__dict__") else str(r.usage),
                      "wire": str(wire)}, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
