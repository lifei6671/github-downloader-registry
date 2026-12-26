import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import call, patch

import sync_submissions as sync


MASTER, HEAD, BOT_ID = "a" * 64, "b" * 64, 370553769
REPO = dict(id=int(sync.SOURCE))
PR = dict(number=107, state="open", draft=False, locked=False, labels=[], mergeable=True,
          user=dict(type="Bot", id=BOT_ID), base=dict(repo=REPO, ref="master", sha="old"),
          head=dict(repo=REPO, ref="bot/discover/123", sha=HEAD))
FILE = dict(status="added", filename="packages/example/app.json")
DIFF = dict(behind_by=1, ahead_by=3, files=[FILE])


class SyncSubmissions(unittest.TestCase):
    def setUp(self):
        output = patch.object(sync, "print", create=True)
        output.start()
        self.addCleanup(output.stop)

    def test_only_open_same_repo_bot_additions(self):
        self.assertTrue(sync.eligible(PR, BOT_ID))
        for change in (dict(state="closed"), dict(draft=True), dict(locked=True),
                       dict(labels=[dict(name="rejected")]), dict(user=dict(type="User", id=BOT_ID)),
                       dict(user=dict(type="Bot", id=1)), dict(base=dict(PR["base"], ref="other")),
                       dict(base=dict(PR["base"], repo=dict(id=1))),
                       *(dict(head=dict(PR["head"], **update)) for update in (
                           dict(repo=None), dict(repo=dict(id=1)), dict(sha="invalid"),
                           dict(ref="bot/repair/123"), dict(ref="dev/maintenance-test"),
                           dict(ref="bot/discover/123/other")))):
            with self.subTest(change=change):
                self.assertFalse(sync.eligible(dict(PR, **change), BOT_ID))

    def test_update_uses_actual_master_and_exact_head(self):
        with (patch.object(sync, "api", side_effect=[DIFF, PR, dict(object=dict(sha=MASTER))]) as read,
              patch.object(sync, "command") as write):
            sync.sync_one(PR, MASTER, BOT_ID)
            self.assertEqual(read.call_args_list, [call(f"compare/{MASTER}...{HEAD}?per_page=1"),
                                                  call("pulls/107"), call("git/ref/heads/master")])
            write.assert_called_once_with("gh", "api", "--method", "PUT",
                                          f"repos/{sync.REPO}/pulls/107/update-branch",
                                          "-f", f"expected_head_sha={HEAD}", timeout=30)

    def test_no_write_for_current_unsafe_or_changed_branches(self):
        for replies in ([dict(DIFF, behind_by=0)], [dict(DIFF, ahead_by=0)],
                        [dict(DIFF, ahead_by=sync.SYNC_DEPTH - 1)], [dict(DIFF, files=[FILE, FILE])],
                        [dict(DIFF, files=[dict(FILE, status="modified")])],
                        [dict(DIFF, files=[dict(FILE, filename=".github/workflows/other.yml")])],
                        [DIFF, dict(PR, draft=True)], [DIFF, dict(PR, mergeable=False)],
                        [DIFF, dict(PR, head=dict(PR["head"], sha="c" * 64))],
                        [DIFF, PR, dict(object=dict(sha="new"))]):
            with (self.subTest(replies=replies), patch.object(sync, "api", side_effect=replies),
                  patch.object(sync, "command") as write):
                sync.sync_one(PR, MASTER, BOT_ID)
                write.assert_not_called()

    def test_one_failed_update_does_not_block_other_pages(self):
        other = dict(PR, number=111)
        pages = [[dict(PR, draft=True), PR], [other]]
        with (patch.object(sync, "command", return_value=json.dumps(pages)),
              patch.object(sync, "sync_one", side_effect=[subprocess.CalledProcessError(1, "gh"), None]) as update,
              self.assertRaisesRegex(ValueError, r"Failed to sync PRs \[107\]")):
            sync.sync(MASTER, BOT_ID)
        self.assertEqual(update.call_args_list, [call(PR, MASTER, BOT_ID), call(other, MASTER, BOT_ID)])

    def test_master_push_uses_app_token_and_synchronize_rechecks(self):
        import yaml
        workflows = Path(".github/workflows")

        def load(name):
            return yaml.load((workflows / name).read_text(encoding="utf8"), Loader=yaml.BaseLoader)

        workflow = load("sync-submissions.yml")
        self.assertEqual(workflow["on"], dict(push=dict(branches=["master"])))
        self.assertEqual(workflow["permissions"], dict(contents="read"))
        job = workflow["jobs"]["sync"]
        self.assertIn("vars.DISCOVERY_WRITE == 'true'", job["if"])
        self.assertEqual(job["environment"], "discovery-submission")
        checkout, app, update = job["steps"]
        self.assertEqual(checkout["with"], {"persist-credentials": "false"})
        self.assertEqual(app["with"]["repositories"], "github-downloader-registry")
        self.assertEqual(update["env"]["GH_TOKEN"], "${{ steps.app.outputs.token }}")
        self.assertIn("synchronize", load("validate.yml")["on"]["pull_request_target"]["types"])
