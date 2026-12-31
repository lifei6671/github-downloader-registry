"""Publisher round trips. No network or GitHub credentials are used."""
import base64
import json
import unittest
from unittest.mock import patch

import publish as pub


class Artwork(unittest.TestCase):
    def setUp(self):
        self.catalog = b'{"catalog_id":"test","revision":4}'
        self.pack = dict(catalog_id="test", snapshot_hash=pub.sha(self.catalog), icons=[], apps=[])
        self.small = pub.compact(self.pack)
        self.pack["apps"] = [dict(package_id=str(i), assets=[dict(name="附件"*1000)]) for i in range(150)]
        self.pack["icons"] = [dict(repository=dict(id=str(i)), data="abc"*3000) for i in range(150)]
        self.data = pub.compact(self.pack)
        self.files = pub.icon_files(self.data)

    def previous(self, files):
        names = sorted([pub.FILE, *files])
        def read(rev, name, maximum):
            self.assertLessEqual(len(files[name]), maximum)
            return files[name]
        with patch("publish.git", return_value="\n".join(names)), patch("publish.blob", side_effect=read):
            return pub.previous_icons("prior")

    def test_legacy_and_complete_round_trip(self):
        self.assertEqual(pub.icon_files(self.small), {pub.ICONS: self.small})
        self.assertEqual(self.previous(pub.icon_files(self.small)), self.small)
        self.assertEqual(self.previous(self.files), self.data)
        self.assertEqual(len(self.files), 5)
        self.assertTrue(all(len(v) <= pub.PART_BYTES for v in self.files.values()))
        self.assertEqual(json.loads(self.files[pub.ICONS])["snapshot_hash"], pub.sha(self.catalog))
        self.assertEqual(json.loads(self.previous(self.files)), self.pack)
        boundary = self.small.ljust(pub.PART_BYTES)
        self.assertNotIn(pub.ICON_INDEX, pub.icon_files(boundary))
        self.assertEqual(self.previous(pub.icon_files(boundary+b" ")), boundary+b" ")
        with patch("publish.ICONS_LIMIT", pub.PART_BYTES), self.assertRaises(ValueError):
            pub.icon_files(self.data)

    def test_catalog_index_is_independent_of_icons_and_release_assets(self):
        app = dict(package_id="demo", repository=dict(id="42", owner="a", name="b"),
                   stars=0, language="Go", checked_at="2026-12-29T00:00:00Z")
        pack = dict(self.pack, apps=[dict(app, assets=[{}], release={"tag": "v1"})])
        snapshot = pub.compact(dict(schema_version=1, match_version=1, catalog_id="test",
                                    packages=[dict(id="demo", repository=app["repository"])]))
        pack["snapshot_hash"] = pub.sha(snapshot)
        data = pub.stats.publication(snapshot, {}, None, pack)
        self.assertEqual(json.loads(data)["apps"], [app])
        index = pub.catalog_index("test", pub.sha(snapshot), data)
        self.assertEqual(json.loads(index), dict(version=1, catalog_id="test",
            snapshot_hash=pub.sha(snapshot), extensions=dict(stats=dict(version=1, size=len(data),
                                                                        sha256=pub.sha(data)))))
        self.assertEqual(self.previous({**self.files, pub.CATALOG_INDEX: index, pub.stats.FILE: data}), self.data)
        self.assertEqual(pub.stats.publication(snapshot, {}, None, dict(pack, icons=[])), data)

    def test_relay_chain_and_legacy_views(self):
        for pack in (self.small, self.data):
            files = {**pub.icon_files(pack), pub.listings.FILE: b"{}", pub.stats.FILE: b"[]"}
            raw = pub.catalog_index("test", pub.sha(self.catalog), files[pub.stats.FILE], files)
            marker = pub.INDEX_MARKER + pub.sha(raw)
            files.update({pub.CATALOG_INDEX: raw, marker: b""})
            self.assertEqual(self.previous(files), pack)
            index = json.loads(raw)
            self.assertEqual(index["version"], 1)
            self.assertEqual(index["snapshot_hash"], pub.sha(self.catalog))
            self.assertEqual(files[pub.ICONS], pub.icon_files(pack)[pub.ICONS])
            for key, name in (("icons_index", pub.ICON_INDEX), ("icons", pub.ICONS),
                              ("listings", pub.listings.FILE), ("stats", pub.stats.FILE)):
                if name not in files:
                    self.assertNotIn(key, index["extensions"])
                    continue
                self.assertEqual(index["extensions"][key], dict(
                    version=1, size=len(files[name]), sha256=pub.sha(files[name])))
            with self.assertRaisesRegex(ValueError, "index marker"):
                self.previous({**files, pub.CATALOG_INDEX: raw + b" "})

    def test_rejects_missing_extra_corrupt_and_misbound_parts(self):
        files = self.files
        first = "icons-0.part"
        index = json.loads(files[pub.ICON_INDEX])
        for changed in (
            {k:v for k,v in files.items() if k != first},
            {**files, "unrelated": b""},
            {**files, first: files[first][:-1]},
            {**files, first: bytes(pub.PART_BYTES)},
            *({**files, pub.ICON_INDEX: pub.compact(dict(index, **values))} for values in (
                dict(version=2), dict(size=pub.ICONS_LIMIT+1), dict(parts=[]),
                dict(snapshot_hash="wrong"), dict(sha256="wrong"))),
        ):
            with self.assertRaises(ValueError):
                self.previous(changed)

    def test_stage_writes_exact_bytes_in_one_verified_tree(self):
        files = {pub.FILE:self.catalog, **self.files}
        blobs, staged = {}, {}
        def create(endpoint, **body):
            if endpoint == "blobs":
                data = base64.b64decode(body["content"], validate=True)
                blobs[pub.sha(data)] = data
                return pub.sha(data)
            if endpoint == "trees":
                for entry in body["tree"]:
                    staged[entry["path"]] = (blobs[entry["sha"]] if "sha" in entry else entry["content"].encode())
                return "tree"
            self.assertEqual(body["parents"], ["prior"])
            self.assertEqual(body["tree"], "tree")
            return "commit"
        def api(path):
            if path == "git/commits/commit":
                return dict(tree=dict(sha="tree"),parents=[dict(sha="prior")])
            self.assertEqual(path, "git/trees/tree")
            return dict(tree=[dict(path=k,sha=pub.sha(v),mode="100644",type="blob") for k,v in sorted(staged.items())])
        manifest = dict(source="master",revision=4,prior="prior")
        with patch("publish.check_manifest",return_value=(manifest,files,["prior"])), \
                patch("publish.create",side_effect=create), patch("publish.api",side_effect=api), \
                patch("publish.git",side_effect=lambda *args,data: pub.sha(data)), patch("publish.output"):
            pub.stage()
        self.assertEqual(staged,files)
        self.assertEqual(len(blobs),3)
