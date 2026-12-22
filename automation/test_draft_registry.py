import json
from pathlib import Path
import unittest
from unittest.mock import patch

import draft_registry
from registry import MAIN, REPO, digest, tool_files


class RegistryDraftTest(unittest.TestCase):
    def setUp(self):
        self.commit = "a" * 40
        self.run = dict(event="push", path=".github/workflows/registry.yml", head_sha=self.commit,
                        head_repository=dict(full_name=MAIN), conclusion="success", head_branch="registry-v0.4.11")
        self.drafts = []
        self.corrupt = False
        self.enterContext(patch("draft_registry.command", side_effect=self.command))
        self.enterContext(patch("builtins.print"))

    def command(self, *args):
        if args == ("gh", "api", f"repos/{MAIN}/actions/runs/42"):
            return json.dumps(self.run)
        if args[:3] == ("gh", "run", "download"):
            self.assertEqual(args[3:-1], ("42", "--repo", MAIN, "--name", "registry-bundle", "--dir"))
            root = Path(args[-1])
            lines = []
            for name in tool_files("0.4.11").values():
                file = root / name
                file.write_bytes(name.encode())
                mode = " *" if name.endswith(".exe") else "  "
                lines.append(digest(file) + mode + name)
            (root / "SHA256SUMS").write_text("\n".join(lines))
            if self.corrupt:
                file.write_bytes(b"changed")
        elif args == ("gh", "api", f"repos/{REPO}/commits/master"):
            return json.dumps(dict(sha="b" * 40))
        else:
            self.drafts.append(args)
            return b"draft"

    def test_read_only_by_default_and_draft_in_registry_only(self):
        draft_registry.prepare("42", self.commit)
        self.assertFalse(self.drafts)
        draft_registry.prepare("42", self.commit, draft=True)
        [cmd] = self.drafts
        self.assertEqual(cmd[:10], ("gh", "release", "create", "registry-v0.4.11", "--repo", REPO,
                                   "--target", "b" * 40, "--draft", "--latest=false"))
        self.assertEqual([p.name for p in cmd[-4:]], [*tool_files("0.4.11").values(), "SHA256SUMS"])

    def test_reject_untrusted_builds_and_bad_digest(self):
        for key, value in (("event", "workflow_dispatch"), ("head_branch", "v0.4.11"),
                           ("head_branch", "registry-v0.4.10"), ("conclusion", "failure"),
                           ("head_sha", "f" * 40), ("path", ".github/workflows/release.yml"),
                           ("head_repository", dict(full_name="other/repo"))):
            with self.subTest(key=key), patch.dict(self.run, {key: value}), self.assertRaises(ValueError):
                draft_registry.prepare("42", self.commit, draft=True)
        self.corrupt = True
        with self.assertRaises(ValueError):
            draft_registry.prepare("42", self.commit, draft=True)
        self.assertFalse(self.drafts)
