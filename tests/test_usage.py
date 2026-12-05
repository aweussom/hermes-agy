"""agy usage --json parsing (offline)."""
import json
import sys
import unittest
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    _stream.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agy_acp"))
from usage import parse_usage  # noqa: E402


def body(groups, **over):
    b = {"status": "SUCCESS", "num_turns": 0, "command": {"name": "usage", "data": {"groups": groups}}}
    b.update(over)
    return json.dumps(b)


class TestParse(unittest.TestCase):
    def test_windows(self):
        out = parse_usage(body([{"name": "Gemini Models", "buckets": [
            {"window": "5h", "remaining_fraction": 0.42, "reset_time": "2026-12-06T03:01:51Z"},
            {"window": "weekly", "remaining_fraction": 1, "reset_time": "1970-01-01T00:00:00Z"}]}]))
        self.assertEqual(out[0][:3], ("Gemini", "5h", 42))
        self.assertEqual(out[0][3].year, 2026)
        self.assertIsNone(out[1][3])

    def test_model_turn_is_not_usage(self):
        self.assertIsNone(parse_usage(body([], num_turns=1)))

    def test_garbage(self):
        self.assertIsNone(parse_usage("not json"))
        self.assertIsNone(parse_usage(body([{"name": "X", "buckets": [{"window": "5h"}]}])))


if __name__ == "__main__":
    unittest.main()
