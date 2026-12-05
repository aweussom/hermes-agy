"""Plan quota for Hermes' /usage, from `agy usage --json`.

`agy usage` (agy >= 1.5.22) answers from the signed-in session without a
model turn and takes no --gemini-dir: it reads the machine's agy login,
which is what oauth mode runs on. Never `agy -p /usage`: on 1.5.25 print
mode sends that to the model as a prompt. Parser from agentry
(backends.py `_parse_plan_usage`), shape as in hermes-antigravity-oauth.
"""
from __future__ import annotations

import datetime
import json
import os
import subprocess

try:
    from .runtime import resolve_agy
except ImportError:          # flat source tree
    from runtime import resolve_agy


def parse_usage(stdout: str) -> list[tuple[str, str, int, datetime.datetime | None]] | None:
    """[(group, window, percent left, reset|None)], or None unless the output
    is a genuine usage command response (num_turns 0)."""
    try:
        body = json.loads(stdout)
    except (ValueError, TypeError):
        return None
    if not isinstance(body, dict) or body.get("status") != "SUCCESS" or body.get("num_turns") != 0:
        return None
    command = body.get("command")
    if not isinstance(command, dict) or command.get("name") != "usage" \
            or not isinstance(command.get("data"), dict):
        return None
    windows = []
    for group in command["data"].get("groups") or []:
        if not isinstance(group, dict):
            continue
        words = str(group.get("name") or "").split()
        if words and words[-1].lower() == "models":
            words = words[:-1]
        label = " ".join(words).replace(" and ", "/") or "?"
        for bucket in group.get("buckets") or []:
            if not isinstance(bucket, dict):
                continue
            rem = bucket.get("remaining_fraction")
            if isinstance(rem, bool) or not isinstance(rem, (int, float)):
                continue
            left = round(min(1.0, max(0.0, float(rem))) * 100)
            reset = None
            try:
                reset = datetime.datetime.fromisoformat(
                    str(bucket.get("reset_time")).replace("Z", "+00:00"))
                if reset.tzinfo is None:
                    reset = reset.replace(tzinfo=datetime.timezone.utc)
                if reset.year < 2000:          # untouched bucket: the Unix epoch
                    reset = None
            except ValueError:
                reset = None
            windows.append((label, str(bucket.get("window") or bucket.get("id") or "?"), left, reset))
    return windows or None


def fetch_usage(timeout: float = 30.0):
    exe = resolve_agy()
    env = dict(os.environ)
    for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "AGY_ADC_AUTH"):
        env.pop(k, None)
    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    try:
        r = subprocess.run([exe, "usage", "--json"], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_usage(r.stdout) if r.returncode == 0 else None
