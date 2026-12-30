import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from policy import ROOT, dictionary, load, parse


class PolicyTest(unittest.TestCase):
    def test_mode_matrix(self):
        cfg = load()
        source = dict(categories=[dict(id=k) for k in dictionary()["categories"]])
        cfg["discovery"]["categories"] = {"cli": "cli"}
        lock = dict(version="0.4.6")
        fixtures = {ROOT/"automation/policy.json": cfg, ROOT/"automation/tool-version.json": lock,
                    ROOT/"catalog.source.json": source}
        read = Path.read_bytes

        def read_fixture(path):
            return json.dumps(fixtures[path]).encode() if path in fixtures else read(path)

        with patch.object(Path, "read_bytes", read_fixture):
            for classification in ("off", "report", "active"):
                for quality in ("off", "report", "active"):
                    with self.subTest(classification=classification, quality=quality):
                        cfg["classification"]["mode"] = classification
                        cfg["quality"]["mode"] = quality
                        self.assertEqual(load(), cfg)
                        if classification != "off" or quality != "off":
                            with patch.dict(lock, version="0.4.5"), self.assertRaisesRegex(ValueError, "upgrade"):
                                load()
            with patch.dict(source, categories=[dict(id="cli")]), self.assertRaisesRegex(ValueError, "migrated"):
                load()

    def test_policy(self):
        policy = load()["submission"]
        self.assertLessEqual(policy["max_new_prs_per_utc_day"], 3)
        self.assertEqual(policy["max_issue_prs_per_utc_day"], 20)
        self.assertLessEqual(policy["max_open_bot_prs"], 10)
        with self.assertRaises(ValueError):
            parse('{"dry_run":true,"dry_run":false}')
        for group, key, bad in [
            ("submission", "dry_run", 0), ("submission", "max_open_bot_prs", 11),
            ("submission", "max_issue_prs_per_utc_day", 21),
            ("ai", "enabled", True), ("ai", "url", "http://example.org"),
            ("discovery", "star_reference", 499),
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
