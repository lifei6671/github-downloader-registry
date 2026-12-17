"""Run from the checkout root with python3 -m unittest discover -s automation."""
import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import zipfile

import publish
import registry


def state_zip(state, name="state.json"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(name, json.dumps(state))
    return buf.getvalue()


class WorkflowTest(unittest.TestCase):
    def test_tool_gate(self):
        lock = json.loads(registry.LOCK.read_bytes())
        registry.verify_lock(lock)
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            asset = lock["artifacts"][registry.PLATFORM]
            with patch("registry.command", side_effect=FileNotFoundError) as cmd:
                with self.assertRaises(FileNotFoundError):
                    registry.acquire(base, lock)
                cmd.assert_called_once()
            tool = base / asset["name"]
            tool.write_bytes(b"not an executable")
            with patch("registry.command") as cmd:
                with self.assertRaises(ValueError):
                    registry.acquire(base, lock)
                cmd.assert_not_called()
            asset["sha256"] = registry.digest(tool)
            with patch("registry.command", return_value=b'{"platform":"other"}'):
                with self.assertRaises(ValueError):
                    registry.acquire(base, lock)
            asset["name"] = "../candidate"
            with self.assertRaises(ValueError):
                registry.verify_lock(lock)

    def test_pr(self):
        with patch("registry.command") as git:
            for change in (b"automation/tool-version.json\0", b".github/workflows/publish.yml\0",
                           b"packages/a/a.json\0packages/b/b.json\0", b"packages/a/a.json"):
                git.return_value = change
                with self.assertRaises(ValueError):
                    registry.candidate(Path("."), "base", "head")
            git.side_effect = [b"packages/a/a.json\0", b"120000 blob link"]
            with self.assertRaises(ValueError):
                registry.candidate(Path("."), "base", "head")
        event = {"number": 1, "base": {"sha": "base", "ref": "master"}, "head": {"sha": "head"},
                 "changed_files": 1, "state": "open"}
        with patch("registry.remote", return_value="base"), patch("registry.api") as api:
            for change in ({"head": {"sha": "next"}}, {"base": {"sha": "next"}}, {"changed_files": 2}):
                api.return_value = dict(event, **change)
                with self.assertRaises(ValueError):
                    registry.current_pr(event)

    def test_publication(self):
        with patch("publish.remote") as ref, patch("publish.git") as git:
            for moved in [["new"], ["old", "new"], [""]]:
                ref.side_effect = moved
                with self.assertRaises(ValueError):
                    publish.push("candidate", "old", "master")
            git.assert_not_called()
            git.side_effect = subprocess.CalledProcessError(1, "push")
            ref.side_effect = ["old", "master", "candidate"]
            publish.push("candidate", "old", "master")
            self.assertEqual(git.call_count, 1)
            ref.side_effect = ["old", "master", "old"] * 2
            with self.assertRaises(RuntimeError):
                publish.push("candidate", "old", "master")
            self.assertEqual(git.call_count, 3)

    def test_state(self):
        with patch.dict("os.environ", GITHUB_RUN_ATTEMPT="2"):
            with self.assertRaises(ValueError):
                publish.generate(None)
        now = 1800000000
        state = dict(source_repo_id=registry.SOURCE, schema_version=1, match_version=1,
                     catalog_id=json.loads(Path("catalog.source.json").read_bytes())["catalog_id"],
                     checked=now, cooldown=0, entries=[], snapshot_hash=hashlib.sha256(b"x").hexdigest())
        self.assertTrue(publish.state_bytes(state_zip(state), b"x\n", now, True))
        for old in (b"", b"previous", b"x"):
            cooldown = dict(state, cooldown=now + 90)
            with self.assertRaises(RuntimeError):
                publish.state_bytes(state_zip(cooldown), old, now, False)
            with self.assertRaises(ValueError):
                publish.state_bytes(state_zip(cooldown), old, now+91, False)
        for raw, old, success in ((state_zip(state), b"x", False), (state_zip(state), b"y", True),
                                  (state_zip(state, "../state.json"), b"x", True),
                                  (state_zip(dict(state, checked=0)), b"x", True),
                                  (state_zip(dict(state, source_repo_id="fake")), b"x", True)):
            with self.assertRaises(ValueError):
                publish.state_bytes(raw, old, now, success)
        run = dict(id=1, path=publish.WORKFLOW, head_repository={"id": int(registry.SOURCE)},
                   head_branch="master", event="schedule", status="completed", conclusion="success",
                   created_at="2027-01-15T08:00:00Z")
        self.assertTrue(publish.usable(run, 2, now))
        for change in (dict(status="cancelled"), dict(event="pull_request_target"), dict(id=3),
                       dict(head_branch="catalog"), dict(path="evil"), dict(head_repository={"id": 0})):
            self.assertFalse(publish.usable(dict(run, **change), 2, now))
