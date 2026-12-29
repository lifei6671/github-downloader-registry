import json
import unittest
from unittest.mock import patch

import listings


def snapshot(revision, *ids):
    return json.dumps(dict(catalog_id="test", revision=revision, updated_at=f"2026-12-{revision:02}T00:00:00Z",
                           packages=[dict(id=f"github:{i}", name=f"v{revision}") for i in ids])).encode()


class Listings(unittest.TestCase):
    def test_first_publication_survives_refresh_removal_and_return(self):
        first, next_, last = snapshot(1, 1, 2), snapshot(2, 2, 3), snapshot(3, 1, 2, 3)
        history = listings.publication(first, "", None, None)
        history = listings.publication(next_, "first", first, history)
        history = listings.publication(last, "second", next_, history)
        self.assertEqual(listings.dates(json.loads(history), json.loads(last), last),
                         {"github:1": "2026-12-01T00:00:00Z", "github:2": "2026-12-01T00:00:00Z",
                          "github:3": "2026-12-02T00:00:00Z"})
        self.assertEqual(listings.publication(last, "last", last, history), history)

    def test_checked_baseline(self):
        index = json.loads(listings.BASELINE.read_bytes())
        entries = {e["package_id"]: e["listed_at"] for e in index["entries"]}
        self.assertEqual(len(entries), 525)
        self.assertEqual(index["revision"], 101)
        self.assertEqual(entries["github:1511928763"], "2026-12-29T00:32:45Z")
        self.assertEqual(entries["github:1441036567"], "2026-12-29T00:34:25Z")

    def test_replay_and_migration_gap(self):
        first, second, last = snapshot(1, 1), snapshot(2, 1, 2), snapshot(3, 2, 3)
        with patch("listings.git", return_value="a\nb\nc"), patch("listings.command", side_effect=[first, second, last]):
            full = listings.replay("c")
        base = json.loads(listings.publication(first, "", None, None))
        with patch("listings.git", return_value="a\nb\nc"), patch("listings.command", side_effect=[first, second, last]):
            self.assertEqual(listings.replay("c", base), full)
        with patch("listings.git", return_value="a\nc"), patch("listings.command", side_effect=[first, last]):
            with self.assertRaises(ValueError):
                listings.replay("c")

    def test_reject_corrupt_previous_index(self):
        raw = snapshot(1, 1)
        index = json.loads(listings.publication(raw, "", None, None))
        rows = index["entries"]
        for changed in (dict(snapshot_hash="wrong"), dict(catalog_id="other"), dict(revision=2),
                        dict(entries=[]), dict(entries=rows*2),
                        dict(entries=[dict(rows[0], listed_at="2026-12-30T00:00:00Z")])):
            with self.assertRaises(ValueError):
                listings.publication(snapshot(2, 2), "first", raw, json.dumps(dict(index, **changed)))
