import json
import tempfile
import unittest
from pathlib import Path

from policy import load, parse


class PolicyTest(unittest.TestCase):
    def test_policy(self):
        policy = load()["submission"]
        self.assertLessEqual(policy["max_new_prs_per_utc_day"], 3)
        self.assertLessEqual(policy["max_open_bot_prs"], 10)
        with self.assertRaises(ValueError):
            parse('{"dry_run":true,"dry_run":false}')
        for group, key, bad in [
            ("submission", "dry_run", 0), ("submission", "max_open_bot_prs", 11),
            ("ai", "enabled", True), ("ai", "url", "http://example.org"),
            ("discovery", "excluded", ["1", "1"]), ("discovery", "categories", {"a": "fake"}),
            ("discovery", "max_search_pages_per_run", -1)]:
            p = load()
            p[group][key] = bad
            with tempfile.TemporaryDirectory() as d:
                f = Path(d) / "policy.json"
                f.write_text(json.dumps(p))
                with self.assertRaises(ValueError):
                    load(f)
        with self.assertRaises(FileNotFoundError):
            load(f)
