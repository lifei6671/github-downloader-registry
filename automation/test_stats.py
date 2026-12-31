"""Offline publication and rollback tests for the optional statistics extension."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import listings
import publish
import registry
import stats


class Statistics(unittest.TestCase):
    def setUp(self):
        self.repo = dict(id="42", owner="example", name="project")
        self.key = "github:42"
        self.package = dict(id=self.key, repository=self.repo, tags=["not-a-topic"])
        self.date = "2026-12-28T00:00:00Z"
        self.later = "2026-12-29T00:00:00Z"
        self.catalog = dict(schema_version=1, match_version=1, catalog_id="test",
                            revision=4, updated_at=self.date, packages=[self.package])
        self.snapshot = publish.compact(self.catalog)
        self.sha = publish.sha(self.snapshot)
        self.pack = dict(catalog_id="test", snapshot_hash=self.sha, icons=[], apps=[])
        self.sample = dict(stars=9, language="Go", topics=["git"], checked_at=self.date)
        self.record = dict(self.sample, package_id=self.key, repository=self.repo)

    def read(self, raw):
        return stats.decode(raw, self.catalog, self.sha)

    def test_first_topics_rotation_preserves_backoff_and_known_empty_topics(self):
        rows = {self.key: dict(self.record)}
        del rows[self.key]["topics"]
        cases = [
            ("0.4.15", rows, 200),
            ("0.4.16", rows, 100),
            ("0.4.16", {self.key: dict(self.record, topics=[])}, 200),
        ]
        for version, previous, due in cases:
            with self.subTest(version=version, due=due), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp) / "state.json"
                entries = [dict(package_id=str(i), next_due_at=200, failures=0)
                           for i in range(5)]
                entries[0]["package_id"] = self.key
                entries[1]["failures"] = 1
                entries[2]["poll_at"] = 150
                entries[3]["staged"] = {}
                entries[4]["next_due_at"] = 50
                state.write_bytes(publish.compact(dict(entries=entries)))
                artwork = publish.compact(dict(apps=[dict(package_id=e["package_id"]) for e in entries]))
                publish.backfill_missing_apps(state, artwork, 100, version, previous)
                actual = json.loads(state.read_bytes())["entries"]
                self.assertEqual([e["next_due_at"] for e in actual], [due, 200, 200, 200, 50])

    def test_partial_update_and_legacy_rollback_keep_original_field_times(self):
        first = stats.publication(self.snapshot, {}, {self.key: self.sample}, self.pack)
        saved = self.read(first)
        self.assertEqual(saved[self.key], self.record)
        self.assertEqual(first, stats.publication(self.snapshot, saved, {}, self.pack))
        partial = dict(stars=0, language="", checked_at=self.later)
        revised = stats.publication(self.snapshot, saved, {self.key: partial}, self.pack)
        current = self.read(revised)
        self.assertEqual(current[self.key], dict(self.record, **partial, topics_at=self.date))
        legacy = dict(self.pack, apps=[dict(partial, repository=self.repo, package_id=self.key)])
        self.assertEqual(revised, stats.publication(self.snapshot, saved, None, legacy))
        self.assertEqual(revised, stats.publication(self.snapshot, current, {self.key: self.sample}, self.pack))
        changed = stats.publication(self.snapshot, current, {self.key: dict(checked_at=self.later, topics=[])}, self.pack)
        self.assertEqual(self.read(changed)[self.key], dict(self.record, **partial, topics=[]))

    def test_unknown_fields_cannot_change_core_or_cross_repository(self):
        update = dict(self.sample, release={"tag": "v1"}, assets=[{}], icon="bad")
        raw = stats.publication(self.snapshot, {}, {self.key: update}, self.pack)
        self.assertEqual(self.read(raw)[self.key], self.record)
        other = dict(self.record, repository=dict(self.repo, owner="new"))
        old = {self.key: other}
        self.assertEqual(self.read(stats.publication(self.snapshot, old, {}, dict(self.pack, apps=[other]))), {})
        with self.assertRaisesRegex(ValueError, "unsupported base protocol"):
            stats.publication(publish.compact(dict(self.catalog, schema_version=2)), {}, {}, self.pack)
        for invalid in (dict(stars=-1), dict(stars=True), dict(language=None), dict(topics=None),
                        dict(topics=["bad"] * 21), dict(checked_at="bad"), dict(language_at=self.later)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                stats.publication(self.snapshot, {}, {self.key: dict(self.sample, **invalid)}, self.pack)
        with patch("stats.MAX_BYTES", 1), self.assertRaisesRegex(ValueError, "budget"):
            stats.publication(self.snapshot, {}, {}, self.pack)

    def test_previous_file_bound_to_exact_snapshot_and_repository(self):
        raw = stats.publication(self.snapshot, {}, {self.key: self.sample}, self.pack)
        index = publish.catalog_index("test", self.sha, raw)
        files = {publish.CATALOG_INDEX: index, stats.FILE: raw}
        with patch("publish.git", return_value=stats.FILE), patch("publish.blob",
                side_effect=lambda _, name, limit: files[name]):
            self.assertEqual(publish.previous_stats("old", self.snapshot), {self.key: self.record})
            with self.assertRaisesRegex(ValueError, "prior catalog index"):
                publish.previous_stats("old", self.snapshot + b" ")
            files[stats.FILE] += b" "
            with self.assertRaisesRegex(ValueError, "prior statistics"):
                publish.previous_stats("old", self.snapshot)
        for rows in ([self.record, self.record], [dict(self.record, repository=dict(self.repo, owner="new"))]):
            with self.assertRaisesRegex(ValueError, "statistics repository"):
                self.read(publish.compact(dict(json.loads(raw), apps=rows)))

    def test_stats_only_publication_retains_catalog_and_icons_bytes(self):
        old = stats.publication(self.snapshot, {}, {self.key: self.sample}, self.pack)
        prior = {publish.FILE: self.snapshot, listings.FILE: listings.encode({self.key: self.date}, self.snapshot),
                 publish.ICONS: publish.compact(self.pack), stats.FILE: old,
                 publish.CATALOG_INDEX: publish.catalog_index("test", self.sha, old)}

        def git(cmd, *args):
            if cmd == "rev-parse":
                return "main"
            return args[-1] if args[-1] in prior else "\n".join(sorted(prior))

        with (tempfile.TemporaryDirectory() as folder, patch("publish.OUT", Path(folder)),
              patch("publish.git", side_effect=git), patch("publish.fetch"),
              patch("publish.remote", side_effect=lambda ref: "old" if ref == registry.CAT else "main"),
              patch("publish.blob", side_effect=lambda _, name, limit: prior[name]),
              patch.dict("os.environ", GITHUB_RUN_ID="1", GITHUB_RUN_ATTEMPT="1") as env):
            for name in (publish.FILE, publish.ICONS, stats.FILE):
                (publish.OUT / name).write_bytes(prior[name])
            manifest = publish.OUT / "manifest.json"

            def prepare():
                manifest.write_bytes(publish.compact(dict(source="main", prior="old", revision=4,
                    changed=False, sha256=self.sha, run="1", attempt="1", lock=registry.digest(registry.LOCK),
                    icons_sha256=publish.sha(prior[publish.ICONS]), stats_sha256=registry.digest(publish.OUT / stats.FILE))))
                env["EXPECTED"] = registry.digest(manifest)

            prepare()
            # Upgrade an old publication once even if all application bytes match.
            _, migrated, _ = publish.check_manifest()
            marker = publish.INDEX_MARKER + publish.sha(migrated[publish.CATALOG_INDEX])
            self.assertEqual(migrated[marker], b"")
            prior.update(migrated)
            self.assertIsNone(publish.check_manifest())
            update = dict(checked_at=self.later, topics=["desktop"])
            revised = stats.publication(self.snapshot, self.read(old), {self.key: update}, self.pack)
            (publish.OUT / stats.FILE).write_bytes(revised)
            prepare()
            _, files, parents = publish.check_manifest()
            self.assertEqual(parents, ["old"])
            index = publish.catalog_index("test", self.sha, revised, prior)
            expected = {**prior, stats.FILE: revised, publish.CATALOG_INDEX: index,
                        publish.INDEX_MARKER + publish.sha(index): b""}
            del expected[marker]
            self.assertEqual(files, expected)
