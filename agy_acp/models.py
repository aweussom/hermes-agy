"""The account's model list for Hermes' picker, from `agy models`.

agy lists combined ids (`gemini-4-neon-high`, tab, `Gemini 4 Neon (High)`);
Hermes picks a base model and sends the effort separately, which the
runtime turns back into a combined id.
"""
from __future__ import annotations

import os
import subprocess

try:
    from .runtime import EFFORT_LADDER, resolve_agy
except ImportError:          # flat source tree
    from runtime import EFFORT_LADDER, resolve_agy


def parse_models(stdout: str) -> list[dict] | None:
    """[{id, label, note}] by base model, in agy's order; None if nothing parsed."""
    order: list[str] = []
    info: dict[str, dict] = {}
    for line in stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 2 or not parts[0].strip() or " " in parts[0].strip():
            continue                       # "Fetching available models..." and the like
        mid, name = parts[0].strip(), parts[1].strip()
        base, level = mid, None
        for lv in EFFORT_LADDER:
            if mid.endswith("-" + lv):
                base, level = mid[:-len(lv) - 1], lv
                break
        if base not in info:
            order.append(base)
            info[base] = {"label": name.split(" (")[0] if level else name, "levels": []}
        if level:
            info[base]["levels"].append(level)
    out = []
    for base in order:
        levels = sorted(info[base]["levels"], key=EFFORT_LADDER.index)
        out.append({"id": base, "label": info[base]["label"],
                    "note": ("effort " + "/".join(levels)) if levels else ""})
    return out or None


def fetch_models(timeout: float = 30.0) -> list[dict] | None:
    env = dict(os.environ)
    if os.environ.get("HERMES_AGY_AUTH", "oauth") == "oauth":
        for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "AGY_ADC_AUTH"):
            env.pop(k, None)
    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    try:
        r = subprocess.run([resolve_agy(), "models"], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_models(r.stdout) if r.returncode == 0 else None
