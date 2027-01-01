"""Exercise archive staging, interrupted signing and offline publication."""
import base64
import shutil
import tempfile
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import catalog_head
from policy import parse
import relay_catalog as catalog
import relay_publication as pub
import relay_store
import publish
import registry

POLICY = parse(catalog.POLICY.read_bytes())
NOW = 1800000000


class Publication(unittest.TestCase):
    def test_verify_public_only_touches_fixed_registry_paths(self):
        snapshot = b"catalog"
        relays = b"test"
        index = catalog.compact(dict(snapshot_hash=catalog.sha(snapshot), extensions=dict(relays=catalog.descriptor(relays))))
        body = catalog_head.payload("a"*64, catalog.sha(index), 1, NOW)
        with patch.object(catalog_head, "read", side_effect=[b"signed", index, snapshot, relays]) as read:
            catalog_head.verify_public(body, b"signed")
            self.assertEqual(len(read.call_args_list), 4)
            for call in read.call_args_list:
                self.assertTrue(call.args[0].startswith("https://raw.githubusercontent.com/" + registry.REPO + "/"))

    def test_identity_survives_an_absent_round(self):
        import relay_publication
        original = catalog.entry("a.sample.com", POLICY)
        history = relay_publication.extend_history({}, [original])
        unchanged = relay_publication.extend_history(history, [])
        with self.assertRaises(ValueError):
            relay_publication.extend_history(unchanged, [dict(original, group="another")])


    def test_ban_includes_tip_and_protected_historical_ids(self):
        host = "x.sample.com"
        latest = dict(id="reviewed-latest", host=host, group=host)
        old = catalog.document([latest], 4, [])
        ext = dict(relay_revocations=dict(version=1, revision=4, disabled=[]), relays=catalog.descriptor(old))
        fields = dict(POLICY, blocked=[host])
        with patch.object(catalog, "POLICY") as p, patch.object(pub, "load") as load:
            p.read_bytes.return_value = catalog.compact(fields)
            history = dict(confirmed=dict(identities={"reviewed-prior": dict(latest, id="reviewed-prior")}),
                           pending=dict(identities={"reviewed-pending": dict(latest, id="reviewed-pending")}))
            load.side_effect = lambda ref: ("tip", history if ref == relay_store.ARCHIVE else {})
            module, _ = pub.desired(ext, old, NOW)
            self.assertEqual(set(module["relay_revocations"]["disabled"]),
                             {catalog.identity(host), "reviewed-prior", "reviewed-pending", "reviewed-latest"})

    def test_replacements_are_append_only_across_published_and_pending(self):
        host = "x.sample.net"
        old = dict(host=host, old=catalog.identity(host), id="reviewed-first", group=host)
        newer = dict(host=host, old=old["id"], id="reviewed-next", group="new")
        archives = dict(confirmed=dict(replacements=[old]), pending=dict(replacements=[old, newer]))
        with patch.object(catalog, "POLICY") as path:
            for invalid in ([], [old], [old, dict(newer, group="changed")]):
                path.read_bytes.return_value = catalog.compact(dict(POLICY, replacements=invalid))
                with self.assertRaisesRegex(ValueError, "history changed"):
                    pub.protected_policy(archives)
            path.read_bytes.return_value = catalog.compact(dict(POLICY, replacements=[old, newer]))
            self.assertEqual(pub.protected_policy(archives)["replacements"], [old, newer])

    def test_public_parts_must_be_read_and_reassembled(self):
        snapshot = b"catalog"
        complete = catalog.compact(dict(catalog_id=catalog.CATALOG_ID, snapshot_hash=catalog.sha(snapshot),
                                        padding="a"*publish.PART_BYTES))
        chunks = [complete[:publish.PART_BYTES], complete[publish.PART_BYTES:]]
        parts = dict(version=1, catalog_id=catalog.CATALOG_ID, snapshot_hash=catalog.sha(snapshot),
                     size=len(complete), sha256=catalog.sha(complete), parts=list(map(catalog.sha, chunks)))
        def check(meta, blobs):
            data = catalog.compact(meta)
            index = catalog.compact(dict(catalog_id=catalog.CATALOG_ID, snapshot_hash=catalog.sha(snapshot),
                                         extensions=dict(icons_index=catalog.descriptor(data))))
            body = catalog_head.payload("a"*64, catalog.sha(index), 1, NOW)
            files = {"catalog-head.json": b"signed", "catalog-index.json": index, "catalog.json": snapshot,
                     "icons-index.json": data, **{f"icons-{n}.part": b for n, b in enumerate(blobs)}}
            with patch.object(catalog_head.time, "sleep"), patch.object(catalog_head, "read",
                    side_effect=lambda url, limit: files.get(url.split("/")[-1], b"")) as read:
                catalog_head.verify_public(body, b"signed")
                self.assertEqual(len(read.call_args_list), 6)
        for meta, blobs in ((parts, chunks[:1]), (parts, [chunks[0], b"corrupt"]),
                            (dict(parts, size=len(complete)+1), chunks), (dict(parts, sha256="a"*64), chunks)):
            with self.assertRaises(ValueError):
                check(meta, blobs)
        check(parts, chunks)

    def test_independent_revisions_expiry_and_restore(self):
        data = catalog.snapshot(["x.sample.com"], POLICY)
        proof = dict(sha256=catalog.sha(data), at=NOW)
        full, raw = catalog.publication({}, None, data, POLICY, proof, NOW)
        self.assertEqual(parse(raw)["revision"], 2)
        self.assertEqual(catalog.publication(full, raw, data, POLICY, proof, NOW+1), (full, raw))
        stale, absent = catalog.publication(full, raw, data, POLICY, proof, NOW+catalog.MAX_AGE)
        self.assertIsNone(absent)
        self.assertNotIn("relays", stale)
        self.assertEqual(stale["relay_revocations"]["revision"], 3)
        restored, refreshed = catalog.publication(stale, None, data, POLICY, dict(proof, at=NOW+catalog.MAX_AGE),
                                                   NOW+catalog.MAX_AGE)
        self.assertEqual(parse(refreshed)["revision"], 4)
        self.assertEqual(restored["relays"], catalog.descriptor(refreshed))
        with self.assertRaises(ValueError):
            catalog.previous(restored, refreshed + b"\n")

    def test_replacement_ban_correction_and_reappearance(self):
        host = "x.sample.com"
        old, key = catalog.identity(host), "reviewed-corrected"
        change = dict(host=host, old=old, id=key, group=host, max_file_bytes=8 << 20,
                      integrity_correction_for=[old], reason="maintainer evidence")
        policy = dict(POLICY, replacements=[change])
        raw = catalog.snapshot([host], policy)
        self.assertEqual(parse(raw)["entries"][0]["id"], key)
        self.assertEqual(catalog.rules(policy)[1], [old])
        self.assertEqual(parse(catalog.snapshot([], policy))["entries"], [])
        self.assertEqual(catalog.snapshot([host], policy), raw)
        blocked = dict(policy, blocked=[host, "ghproxy.net"])
        self.assertEqual(set(catalog.rules(blocked)[1]), {old, key, "ghproxy-net"})
        self.assertEqual(parse(catalog.snapshot([host], blocked))["entries"], [])
        with self.assertRaises(ValueError):
            catalog.rules(dict(policy, replacements=[dict(change, reason="")]))
        with self.assertRaises(ValueError):
            catalog.rules(dict(policy, replacements=[dict(change, max_file_bytes=0)]))

    def test_pending_sequence_never_reused(self):
        root = dict(extensions=dict(relay_revocations=dict(version=1, revision=2, disabled=["ghproxy-net"])))
        item = catalog_head.reservation(catalog_head.payload("a"*64, "b"*64, 80, NOW), root, "")
        with patch.object(catalog_head.relay_store, "append", return_value="new"):
            _, next_item = catalog_head.reserve("old", dict(pending=item), "a"*64, "b"*64, NOW, root, "")
            self.assertEqual(next_item["body"]["sequence"], 81)
            with self.assertRaises(ValueError):
                catalog_head.reserve("old", dict(pending=item), "a"*64, "b"*64, NOW, dict(extensions={}), "")
        with patch.object(catalog_head.relay_store, "load", return_value=("", {})), patch.dict(os.environ, clear=True):
            with self.assertRaisesRegex(ValueError, "approve"):
                catalog_head.historical_record("", None, None, "a"*64)
            os.environ["CATALOG_HEAD_BOOTSTRAP"] = "initialize-" + "a"*64
            self.assertEqual(catalog_head.historical_record("", None, None, "a"*64), ("", {}))


@unittest.skipUnless(shutil.which("git"), "git required for isolated publication replay")
class IsolatedPublication(unittest.TestCase):
    def test_local_signing_and_interrupted_confirmation(self):
        with tempfile.TemporaryDirectory() as folder:
            cwd = Path.cwd()
            try:
                os.chdir(folder)
                with patch.dict(os.environ, RELAY_PUBLISH="true", CATALOG_HEAD_BOOTSTRAP="", CATALOG_HEAD_RESTORE=""):
                    with patch.object(relay_store, "stage", self.stage_local):
                        self.exercise_repository()
            finally:
                os.chdir(cwd)

    @staticmethod
    def stage_local(prior, raw, message):
        git = registry.git
        digest = git("hash-object", "-w", "--stdin", data=raw)
        tree = git("mktree", data=f"100644 blob {digest}\t{relay_store.LOG}\n".encode())
        parents = ["-p", prior] if prior else []
        return git("commit-tree", tree, *parents, "-m", message)

    def test_only_verified_archive_commit_gets_status(self):
        with patch.object(publish, "create", side_effect=["tree", "commit"]*3), \
                patch.object(relay_store, "fetch"), patch.object(relay_store, "command") as report, \
                patch.object(relay_store, "git") as git, patch.dict(os.environ, GITHUB_RUN_ID="10"):
            tree = "100644 blob digest\trecord.json"
            for listing, parent in [(tree, "wrong"), ("wrong", "prior")]:
                git.side_effect = ["digest", listing, parent]
                with self.assertRaisesRegex(ValueError, "unexpected staged archive"):
                    relay_store.stage("prior", b"{}", "confirm")
                report.assert_not_called()
            git.side_effect = ["digest", tree, "prior"]
            self.assertEqual(relay_store.stage("prior", b"{}", "confirm"), "commit")
            report.assert_called_once()
            self.assertIn("context=registry/signature-archive", report.call_args.args)

    def exercise_repository(self):
        git = registry.git
        git("init", "--bare", "-q", "origin.git")
        upstream = Path("origin.git").resolve().as_uri()
        git("init", "-q", "-b", "master", "work")
        os.chdir("work")
        git("remote", "add", "origin", upstream)
        git("config", "user.name", "Fixture")
        git("config", "user.email", "fixture@invalid")
        git("config", "core.autocrlf", "false")
        git("config", "commit.gpgsign", "false")
        catalog.DIR.mkdir()
        catalog.POLICY.write_bytes(catalog.compact(POLICY))
        snapshot = catalog.snapshot(["sample.demo.com"], POLICY)
        catalog.SNAPSHOT.write_bytes(snapshot)
        git("add", "relays")
        git("commit", "-qm", "fixture")
        git("push", "-q", "origin", "HEAD:refs/heads/master")
        manifest = catalog.compact(dict(schema_version=1, match_version=1, revision=10, catalog_id=catalog.CATALOG_ID,
                                        updated_at="2026-12-30T00:00:00Z", packages=[]))
        pack = dict(catalog_id=catalog.CATALOG_ID, snapshot_hash=catalog.sha(manifest), icons=[], apps=[])
        observations = publish.stats.publication(manifest, {}, {}, pack)
        extras = {publish.ICONS: catalog.compact(pack), publish.stats.FILE: observations,
                  publish.listings.FILE: publish.listings.encode({}, manifest)}
        index = publish.catalog_index(catalog.CATALOG_ID, catalog.sha(manifest), observations, extras)
        # Create isolated catalog commits without checking out that branch.
        def publish_tree(files, parent="", local=False):
            entries = []
            for name, data in files.items():
                obj = git("hash-object", "-w", "--stdin", data=data)
                entries.append(f"100644 blob {obj}\t{name}\n")
            tree = git("mktree", data="".join(entries).encode())
            parents = ["-p", parent] if parent else []
            commit = git("commit-tree", tree, *parents, "-m", "fixture catalog")
            if not local:
                git("push", "-q", "origin", commit + ":" + registry.CAT)
            return commit

        first = publish_tree({**extras, publish.FILE: manifest, publish.CATALOG_INDEX: index,
                              publish.INDEX_MARKER + catalog.sha(index): b""})
        state = self.stage_local("", catalog.compact(dict(confirmed=dict(sha256=catalog.sha(snapshot), at=NOW))),
                                 "fixture collection")
        git("push", "origin", f"{state}:{relay_store.STATE}")
        with patch("relay_publication.time.time", return_value=NOW):
            with self.assertRaisesRegex(ValueError, "no trusted marketplace baseline"):
                publish.relay_files(first)
            with patch.dict(os.environ, CATALOG_HEAD_BOOTSTRAP="initialize-"+first):
                files, revision = publish.relay_files(first)
        self.assertEqual(revision, 10)
        self.assertEqual(files[publish.FILE], manifest)
        self.assertEqual(parse(files[catalog.FILE])["revision"], 2)
        second = publish_tree(files, first)
        self.assertEqual(git("show", "-s", "--format=%P", second), first)
        private = catalog_head.openssl("genpkey", "-algorithm", "ED25519")
        public = catalog_head.openssl("pkey", "-pubout", "-outform", "DER", data=private)
        pin = Path("fixture.pub")
        pin.write_bytes(base64.b64encode(public[len(catalog_head.PUBLIC_PREFIX):]))
        with patch.object(catalog_head, "PIN", pin):
            os.environ["CATALOG_HEAD_BOOTSTRAP"] = "initialize-" + second
            with patch.object(catalog_head, "confirm", side_effect=RuntimeError("interrupted")):
                with self.assertRaisesRegex(RuntimeError, "interrupted"):
                    catalog_head.publish(private, NOW)
            _, pending = relay_store.load(relay_store.ARCHIVE)
            self.assertEqual(pending["pending"]["body"]["sequence"], 1)
            catalog_head.publish(private, NOW+1)
            _, actual = relay_store.load(relay_store.ARCHIVE)
            self.assertNotIn("pending", actual)
            self.assertEqual(actual["confirmed"]["body"]["sequence"], 1)
            self.assertEqual(actual["confirmed"]["body"]["commit"], second)
            catalog_head.publish(private, NOW+catalog_head.LIFETIME-catalog_head.RENEW)
            _, renewed = relay_store.load(relay_store.ARCHIVE)
            self.assertEqual(renewed["confirmed"]["body"]["sequence"], 2)
            self.assertEqual(renewed["confirmed"]["body"]["commit"], second)
            with self.assertRaisesRegex(ValueError, "republished"):
                catalog_head.publish(private, NOW+catalog.MAX_AGE)
            # Recompute all internal hashes, yet violate the signed history.
            for parent, revision, missing in (("", 11, False), (second, 9, False), (second, 10, False), (second, 11, True)):
                mutated = catalog.compact(dict(parse(manifest), revision=revision, updated_at="2026-12-31T00:00:00Z"))
                changed_pack = dict(pack, snapshot_hash=catalog.sha(mutated))
                changed_stats = publish.stats.publication(mutated, {}, {}, changed_pack)
                candidate = {publish.FILE: mutated, publish.ICONS: catalog.compact(changed_pack),
                             publish.stats.FILE: changed_stats, publish.listings.FILE: publish.listings.encode({}, mutated),
                             catalog.FILE: files[catalog.FILE]}
                if missing:
                    candidate.pop(publish.listings.FILE)
                root = parse(publish.catalog_index(catalog.CATALOG_ID, catalog.sha(mutated), changed_stats, candidate))
                for key in ("relay_revocations", "relays"):
                    root["extensions"][key] = parse(files[publish.CATALOG_INDEX])["extensions"][key]
                idx = catalog.compact(root)
                candidate.update({publish.CATALOG_INDEX: idx, publish.INDEX_MARKER + catalog.sha(idx): b""})
                bad = publish_tree(candidate, parent, local=True)
                with self.subTest(parent=parent, revision=revision, missing=missing), patch("relay_publication.time.time", return_value=NOW+1):
                    with self.assertRaises(ValueError):
                        publish.relay_files(bad)
                    with self.assertRaises(ValueError):
                        pub.check_signed_target(bad, idx, NOW+1)

            # The public child has revision 11 but mismatched app extensions.
            # Rebuild only after approving this exact direct child as the bound.
            changed = catalog.compact(dict(parse(manifest), revision=11))
            broken = catalog.compact(dict(parse(files[publish.CATALOG_INDEX]), snapshot_hash=catalog.sha(changed)))
            next_files = {k: v for k, v in files.items() if not k.startswith(publish.INDEX_MARKER)}
            next_files.update({publish.FILE: changed, publish.CATALOG_INDEX: broken,
                               publish.INDEX_MARKER + catalog.sha(broken): b""})
            third = publish_tree(next_files, second)
            with self.assertRaisesRegex(ValueError, "different snapshot"):
                publish.relay_files(third)
            with patch.dict(os.environ, CATALOG_REBUILD_TIP=third, GITHUB_EVENT_NAME="workflow_dispatch"), \
                    patch("relay_publication.time.time", return_value=NOW+1):
                restored, revision = publish.relay_files(third)
            self.assertEqual(revision, 12)
            self.assertEqual(parse(restored[publish.FILE]), dict(parse(manifest), revision=12))
            self.assertEqual(parse(restored[publish.ICONS])["snapshot_hash"], catalog.sha(restored[publish.FILE]))
            fourth = publish_tree(restored, third)
            self.assertEqual(git("show", "-s", "--format=%P", fourth), third)
            pub.check_signed_target(fourth, restored[publish.CATALOG_INDEX], NOW+1)
