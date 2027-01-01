"""Exercise the release signer offline with throwaway Ed25519 keys."""
import base64
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import catalog_head as head


class CatalogHeadTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pin = Path(tmp.name) / "test.pub"
        self.private = head.openssl("genpkey", "-algorithm", "ED25519")
        public = head.openssl("pkey", "-pubout", "-outform", "DER", data=self.private)
        pin.write_bytes(base64.b64encode(public[len(head.PUBLIC_PREFIX):]))
        self.override("PIN", pin)
        self.now = 1800000000
        self.index = head.compact(dict(version=1, catalog_id=head.CATALOG_ID, extensions={}))
        self.commit = "a" * 64
        self.source = "b" * 64
        self.digest = head.sha(self.index)
        self.marker = head.INDEX_MARKER + self.digest
        self.refs = {head.CAT: self.commit, head.HEAD: self.source, head.BRANCH: ""}
        self.override("fetch", lambda ref, oid: self.assertEqual(self.refs[ref], oid))
        self.override("remote", self.refs.get)
        self.override("git", self.git)
        self.override("blob", self.blob)
        self.raw = None
        self.pushed = 0
        # Model both protected refs in the existing isolated Git double.
        self.archive = ("", {})
        def save(ref, tip, record, message):
            self.assertEqual((ref, tip), (head.relay_store.ARCHIVE, self.archive[0]))
            self.archive = (tip+"a", record)
            return self.archive[0]
        for stub in (patch.object(head.relay_store, "load", side_effect=lambda ref: self.archive),
                     patch.object(head.relay_store, "append", side_effect=save),
                     patch.object(head.relay_publication, "check_signed_target"),
                     patch.dict("os.environ", CATALOG_HEAD_BOOTSTRAP="initialize-" + self.commit, RELAY_PUBLISH="false")):
            stub.start()
            self.addCleanup(stub.stop)

    def override(self, name, value):
        stub = patch.object(head, name, value)
        stub.start()
        self.addCleanup(stub.stop)

    def git(self, *args, data=None):
        if args[0] == "rev-parse":
            return self.source
        if args[0] == "ls-tree":
            return self.marker
        if args[0] == "hash-object":
            self.raw = data
        elif args[0] == "mktree":
            self.assertIn(head.FILE.encode(), data)
        elif "commit-tree" in args:
            if self.refs[head.BRANCH]:
                self.assertEqual(args[args.index("-p") + 1], self.refs[head.BRANCH])
        elif args[0] == "push":
            self.assertEqual(args[1], "origin")
            oid, ref = args[2].split(":")
            self.assertEqual(ref, head.BRANCH)
            self.refs[ref] = oid
            self.pushed += 1
        else:
            self.fail(args)
        return "c" * 64

    def blob(self, ref, name, size):
        if name == head.CATALOG_INDEX:
            self.assertEqual(ref, self.refs[head.CAT])
            return self.index
        self.assertEqual((ref, name), (self.refs[head.BRANCH], head.FILE))
        return self.raw

    def test_sequence_includes_renewals_and_extension_changes(self):
        head.publish(self.private, self.now)
        self.assertEqual(head.verify(self.raw), head.payload(self.commit, self.digest, 1, self.now))
        head.publish(self.private, self.now + 1)
        self.assertEqual(self.pushed, 1)
        renewal = self.now + head.LIFETIME - head.RENEW
        head.publish(self.private, renewal)
        self.assertEqual(head.verify(self.raw)["sequence"], 2)
        self.refs[head.CAT] = "d" * 64
        head.publish(self.private, renewal + 1)
        self.assertEqual(head.verify(self.raw)["sequence"], 3)
        self.assertEqual(self.pushed, 3)

    def test_current_head_skips_catalog_and_expiry_rechecks_it(self):
        head.publish(self.private, self.now)
        with patch.object(head, "fetch", wraps=head.fetch) as fetch:
            head.publish(self.private, self.now + 1)
            fetch.assert_called_once_with(head.BRANCH, self.refs[head.BRANCH])
        self.marker = ""
        with self.assertRaisesRegex(ValueError, "verified index marker"):
            head.publish(self.private, self.now + head.LIFETIME - head.RENEW)
        self.assertEqual(self.pushed, 1)

    def test_signing_is_independent_of_rotation_and_can_follow_failure(self):
        import yaml
        workflows = Path(".github/workflows")
        rotation = yaml.safe_load((workflows / "publish.yml").read_text(encoding="utf-8"))
        automatic = rotation["jobs"]["sign-head"]
        self.assertTrue(automatic["continue-on-error"])
        self.assertEqual(set(automatic["needs"]), {"generate", "stage", "publish"})
        self.assertIn("!cancelled()", automatic["if"])
        self.assertIn("needs.generate.result != 'skipped'", automatic["if"])
        self.assertNotIn("success", automatic["if"])
        self.assertIn("::error::", automatic["steps"][-1]["run"])
        signer = yaml.load((workflows / "sign-catalog.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        self.assertEqual(list(signer["on"]), ["workflow_dispatch"])
        manual = signer["jobs"]["sign-head"]
        self.assertNotIn("needs", manual)
        self.assertNotIn("continue-on-error", manual)
        for job in (automatic, manual):
            self.assertIn("github.ref == 'refs/heads/master'", job["if"])
            self.assertEqual(job["environment"], "catalog")
            self.assertEqual(job["permissions"], {"contents": "write", "statuses": "write"})
            self.assertEqual(job["steps"][1]["env"]["GH_TOKEN"], "${{ github.token }}")
            self.assertEqual(job["steps"][0]["with"]["ref"], "master")
            self.assertEqual(job["steps"][1]["run"], "python3 automation/catalog_head.py")

    def test_wrong_key_marker_and_tampered_history_abort(self):
        with self.assertRaises(ValueError):
            head.publish(head.openssl("genpkey", "-algorithm", "ED25519"), self.now)
        marker, self.marker = self.marker, ""
        with self.assertRaises(ValueError):
            head.publish(self.private, self.now)
        self.assertEqual(self.pushed, 0)
        self.marker = marker
        head.publish(self.private, self.now)
        with self.assertRaises(ValueError):
            head.publish(self.private, self.now - 1)
        previous = json.loads(self.raw)
        previous["signed"]["sequence"] += 1
        self.raw = head.compact(previous)
        with self.assertRaises(subprocess.CalledProcessError):
            head.publish(self.private, self.now + head.LIFETIME)
        self.assertEqual(self.pushed, 1)

    def test_reject_unexpected_catalog_tip(self):
        with self.assertRaisesRegex(ValueError, "unexpected catalog tip"):
            head.publish(self.private, self.now, "d" * 64)
        self.assertEqual(self.pushed, 0)

    def test_tip_moves_before_push(self):
        signer = head.sign

        def move(body, key):
            self.refs[head.CAT] = "e" * 64
            return signer(body, key)

        self.override("sign", move)
        with self.assertRaises(ValueError):
            head.publish(self.private, self.now)
        self.assertEqual(self.pushed, 0)
