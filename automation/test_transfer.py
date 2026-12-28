import base64
import json
import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import discovery_state as state
import transfer as t


OLD = "Old/Widget"
NEW = "New/Updated"
PACKAGE = dict(id="github:123", repository=dict(id="123", owner="Old", name="Widget"),
               name="Widget", profiles=[dict(id="apk")])
PUBLIC = dict(id=123, full_name=NEW, private=False, visibility="public")
BOT = 712
BASE = "a"*64
HEAD = "b"*64


class Transfers(unittest.TestCase):
    def setUp(self):
        self.plan = dict(t.plan_for(PACKAGE, NEW), base=BASE, catalog="catalog", run=9)
        self.budget = Mock()
        self.budget.get.return_value = PUBLIC

    def test_only_locator_and_own_icon_change(self):
        for icon, expected in [
            (t.RAW+"old/widget/hash/app.png", t.RAW+NEW+"/hash/app.png"),
            ("https://github.com/"+OLD+"/blob/master/a.svg", "https://github.com/"+NEW+"/blob/master/a.svg"),
            (t.RAW+"Old/Widget-other/main/a.png", t.RAW+"Old/Widget-other/main/a.png"),
        ]:
            plan = t.plan_for(dict(PACKAGE, icon_url=icon), NEW)
            self.assertEqual(plan["source"], "packages/old/widget.json")
            self.assertEqual(plan["target"], "packages/new/updated.json")
            self.assertEqual(json.loads(plan["content"]), dict(PACKAGE, icon_url=expected,
                             repository=dict(id="123", owner="New", name="Updated")))
        for bad in ("../repo", "team/..", "team/foo/extra", "team/name?query", OLD.lower()):
            with self.assertRaises(ValueError):
                t.plan_for(PACKAGE, bad)
        with patch.object(Path, "exists", return_value=True), self.assertRaises(ValueError):
            t.plan_for(PACKAGE, NEW)

    def test_each_lookup_must_match_public_id_and_canonical_name(self):
        self.assertTrue(t.verified(self.plan, self.budget))
        self.assertEqual([c.args[0] for c in self.budget.get.call_args_list],
                         ["repos/"+OLD, "repos/"+NEW, "repositories/123"])
        for index in range(3):
            for bad in (dict(id=124), dict(private=True), dict(visibility="internal"), dict(full_name=OLD)):
                replies = [PUBLIC]*3
                replies[index] = dict(PUBLIC, **bad)
                self.budget.get.side_effect = replies
                self.assertFalse(t.verified(self.plan, self.budget))

    def test_exact_diff_and_author_required(self):
        plan = self.plan
        diff = b"D\0packages/old/widget.json\0A\0packages/new/updated.json\0"
        with patch("transfer.command", return_value=diff) as cmd, \
                patch("transfer.blob", return_value=plan["content"].encode()) as blob:
            t.check_diff(BASE, HEAD, plan)
            for invalid in (diff+b"M\0automation/registry.py\0", diff.replace(b"D", b"M"), diff[2:]):
                cmd.return_value = invalid
                with self.assertRaises(ValueError):
                    t.check_diff(BASE, HEAD, plan)
            cmd.return_value = diff
            blob.return_value = plan["content"].replace("apk", "tampered").encode()
            with self.assertRaises(ValueError):
                t.check_diff(BASE, HEAD, plan)
        for actor, source in [(BOT+1, int(t.SOURCE)), (BOT, 1)]:
            pr = dict(user=dict(type="Bot", id=actor),
                      head=dict(ref=plan["branch"], repo=dict(id=source)))
            with self.assertRaises(ValueError):
                t.candidate(None, pr, BASE, HEAD, BOT)

    def test_no_duplicate_or_conflicting_submission(self):
        api = Mock(return_value=[])
        self.assertFalse(t.blocked(self.plan, [], api))
        for pr in [dict(ids=["123"]), dict(ids=[], paths=[self.plan["target"]], previous_paths=[]),
                   dict(ids=[], paths=[], previous_paths=[self.plan["source"]])]:
            self.assertTrue(t.blocked(self.plan, [pr], api))
        api.return_value = [dict(state="closed")]
        self.assertTrue(t.blocked(self.plan, [], api))
        self.assertNotEqual(self.plan["branch"], t.plan_for(PACKAGE, "Else/Widget")["branch"])

    def test_pr_ledger_accepts_rename_and_delete_add_for_transfers_only(self):
        plan = self.plan
        pr = dict(number=2, user=dict(id=BOT, type="Bot"), labels=[], merged_at=None, closed_at=None,
                  created_at="2026-12-26T00:00:00Z", updated_at="now", state="open",
                  base=dict(repo=dict(id=int(t.SOURCE)), ref="master", sha=BASE),
                  head=dict(repo=dict(id=int(t.SOURCE)), ref=plan["branch"], sha=HEAD))
        data = plan["content"].encode()
        blob = dict(encoding="base64", size=len(data), content=base64.b64encode(data), sha=HEAD)
        added = dict(status="added", filename=plan["target"], sha=HEAD)
        removed = dict(status="removed", filename=plan["source"], sha=BASE)
        for files in ([dict(added, status="renamed", previous_filename=plan["source"])], [added, removed]):
            result = state.record(Mock(side_effect=[files, blob]), dict(pr, changed_files=len(files)), BOT)
            self.assertEqual(result["ids"], ["123"])
            self.assertTrue(result["bot"])
        for branch in (state.PREFIX+"123", state.REPAIR_PREFIX+"123"):
            pr["head"]["ref"] = branch
            with self.assertRaises(ValueError):
                state.record(Mock(side_effect=[[added, removed], blob]), dict(pr, changed_files=2), BOT)

    @patch.dict(os.environ, BOT_ID=str(BOT))
    @patch("transfer.remote", return_value=HEAD)
    @patch("transfer.current", return_value=True)
    @patch("transfer.existing_branch", return_value="")
    @patch("transfer.publishing", return_value=False)
    @patch("transfer.request")
    def test_only_draft_and_no_writes_on_identity_failure_or_publication(self, request, publishing,
                                                                        existing, current, remote):
        self.budget.api.side_effect = lambda path: {"tree": {"sha": BASE}} if "git/commits" in path else []
        self.budget.get.return_value = dict(PUBLIC, id=124)
        t.submit(self.plan, self.budget, None)
        self.budget.get.return_value = PUBLIC
        publishing.return_value = True
        t.submit(self.plan, self.budget, None)
        request.assert_not_called()
        publishing.return_value = False
        result = dict(number=2, user=dict(id=BOT), head=dict(sha=HEAD), draft=True)
        request.side_effect = [dict(sha=BASE), dict(sha=HEAD), {}, result]
        t.submit(self.plan, self.budget, None)
        self.assertEqual([c.args[0] for c in request.call_args_list],
                         ["git/trees", "git/commits", "git/refs", "pulls"])
        deleted, added = request.call_args_list[0].args[1]["tree"]
        self.assertIsNone(deleted["sha"])
        self.assertEqual(added["content"], self.plan["content"])
        self.assertTrue(request.call_args.args[1]["draft"])
        existing.return_value = HEAD
        request.reset_mock()
        request.side_effect = [result]
        t.submit(self.plan, self.budget, None)
        self.assertEqual([c.args[0] for c in request.call_args_list], ["pulls"])

    def test_shared_daily_quota_and_incomplete_history(self):
        now = 2000000000
        prs = [dict(user=dict(id=BOT), number=n, created_at="2033-05-18T03:32:00Z") for n in range(3)]
        api = Mock(side_effect=[[], prs, {}, {}, {}])
        item = dict(bot=True, open=False, branch=self.plan["branch"], created=now)
        with patch("transfer.record", return_value=item):
            self.assertIsNone(t.available(api, BOT, now))
        self.assertIsNone(t.available(Mock(return_value=[{}]*t.PAGE_SIZE), BOT, now))
        self.assertEqual(t.available(Mock(return_value=[]), BOT, now), [])

    def test_prepare_only_issues_ticket_for_verified_snapshot_with_budget(self):
        run = dict(event="schedule", conclusion="success", id=9, head_sha=BASE)
        row = dict(status="unknown", problem="moved", canonical=NEW, package_id=PACKAGE["id"],
                   path=self.plan["source"])
        catalog = dict(packages=[PACKAGE], revision=77)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old = root/"previous.json"
            old.write_text(json.dumps(catalog))
            src = root/self.plan["source"]
            src.parent.mkdir(parents=True)
            src.write_text(json.dumps(PACKAGE))
            (root/"catalog.source.json").write_text("{}")
            report = dict(items=[row], cooldown=0, source_repo_id=t.SOURCE, checker_version=t.checker(),
                          catalog_commit="catalog", revision=77, snapshot_hash=t.digest(old), requests=470)
            budget = Mock(left=58, cooldown=0, deadline=1000)
            budget.get.return_value = PUBLIC
            budget.api.return_value = []
            ticket = root/"ticket.json"
            output = root/"output"
            policy = t.load()
            with (patch.dict(os.environ, GITHUB_SHA=BASE, BOT_ID=str(BOT), GITHUB_OUTPUT=str(output)),
                  patch("transfer.trusted", return_value=True), patch("transfer.artifact", return_value=report),
                  patch("transfer.snapshot", return_value=("catalog", old, catalog)),
                  patch("transfer.remote", side_effect=lambda ref: BASE if ref == t.HEAD else "catalog"),
                  patch("transfer.load", return_value=policy), patch("transfer.TICKET", ticket),
                  patch("transfer.publishing", return_value=False), patch("transfer.existing_branch"),
                  patch("transfer.acquire", return_value="tool"), patch("transfer.command") as cli,
                  patch("health.LOCK", t.LOCK.resolve()), patch("transfer.LOCK", t.LOCK.resolve())):
                cwd = Path.cwd()
                try:
                    os.chdir(root)
                    t.prepare(run, root, budget)
                    self.assertFalse(ticket.exists())
                    budget.left = 58
                    report.update(requests=425, revision=78)
                    t.prepare(run, root, budget)
                    self.assertFalse(ticket.exists())
                    report.update(revision=77)
                    t.prepare(run, root, budget)
                finally:
                    os.chdir(cwd)
                cli.assert_called_once_with("tool", "validate", root/"source")
                self.assertEqual(output.read_text().strip(), "ready=true")
                self.assertEqual(json.loads(ticket.read_bytes())["content"], self.plan["content"])
                self.assertFalse((root/"source"/row["path"]).exists())

    @patch("transfer.trusted", return_value=True)
    @patch("transfer.artifact")
    @patch("transfer.snapshot")
    def test_only_scheduled_confirmable_moves_reach_snapshot(self, snapshot, artifact, trusted):
        run = dict(event="schedule", conclusion="success")
        for row in [dict(status="unknown", problem="moved"), dict(status="deferred"),
                    dict(status="unknown", problem="not_found", canonical=NEW)]:
            artifact.return_value = dict(items=[row], cooldown=0)
            t.prepare(run, None, self.budget)
        for change in [dict(event="workflow_dispatch"), dict(conclusion="failure")]:
            with self.assertRaises(ValueError):
                t.prepare(dict(run, **change), None, self.budget)
        snapshot.assert_not_called()
