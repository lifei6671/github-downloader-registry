import base64
import json
import subprocess
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from candidates import DAY, eligible, remaining
from discovery_state import (Budget, COOLDOWN, ISSUE_WORKFLOW, STATE, MAX_AGE, OWNER, PREFIX, WORKFLOW, checkpoint,
                             epoch, ledger, record, restore)
from policy import load
from registry import SOURCE, STATE_LIMIT
from test_registry import state_zip

WHEN = "2026-12-16T12:00:00Z"
NOW = epoch(WHEN)
BASE = "a"*40
HEAD = "b"*40
BOT = 101
RID = "123"
IDENTITY = dict(version=1, repo=SOURCE, base=BASE, catalog="uuid", policy="p", tool="t", attempt=1)


def execution(n, conclusion="success"):
    return dict(id=n, run_number=n, run_attempt=1, path=WORKFLOW, head_sha=BASE,
                head_repository={"id": int(SOURCE)}, head_branch="master", status="completed",
                conclusion=conclusion, created_at=WHEN, event="schedule")


def proposal():
    repo = {"id": int(SOURCE)}
    return dict(number=1, title="fake", head=dict(ref=PREFIX+RID, sha=HEAD, repo=repo),
                base=dict(ref="master", sha=BASE, repo=repo), changed_files=1, labels=[],
                user=dict(id=BOT, type="Bot"), state="open", closed_at=None,
                created_at=WHEN, updated_at=WHEN, merged_at=None)


class Checkpoints(unittest.TestCase):
    def test_newer_short_limit_cannot_shorten_an_active_cooldown(self):
        limits = {6: NOW+900, 7: NOW+60}
        def api(path, raw=False):
            if path.startswith("actions/artifacts?"):
                query = parse_qs(urlsplit(path).query)
                size = int(query["per_page"][0])
                page = int(query["page"][0])
                ids = sorted(limits, reverse=True)[(page-1)*size:page*size]
                return dict(artifacts=[dict(id=n, name="discovery-cooldown", expired=False, size_in_bytes=100,
                                      workflow_run=dict(id=n, head_branch="master", head_repository_id=int(SOURCE)))
                                      for n in ids])
            if "workflows/" in path:
                return dict(workflow_runs=[])
            n = int(path.split("/")[2])
            if raw:
                return state_zip(dict(IDENTITY, run=n, timestamp=NOW, cooldown=limits[n]), COOLDOWN)
            return dict(execution(n, "failure"), path=ISSUE_WORKFLOW, event="issues")
        for elapsed in (30, 90):
            self.assertEqual(restore(api, IDENTITY, NOW+elapsed, 8)["cooldown"], NOW+900)
        with patch("discovery_state.PAGE_SIZE", 1):
            self.assertEqual(restore(api, IDENTITY, NOW+90, 8)["cooldown"], NOW+900)
        limits[7] = NOW+1800
        self.assertEqual(restore(api, IDENTITY, NOW+90, 8)["cooldown"], NOW+1800)

    def test_issue_cooldown_survives_burst_without_replacing_history(self):
        from discovery_state import WINDOW
        def api(path, raw=False):
            if path.startswith("actions/artifacts?"):
                self.assertIn("name=discovery-cooldown", path)
                return dict(artifacts=[dict(id=n, name="discovery-cooldown", expired=False, size_in_bytes=100,
                                            workflow_run=dict(id=n, head_branch="master", head_repository_id=int(SOURCE)))
                                       for n in (24, 25, 26)])
            if "workflows/" in path:
                # The most recent full page contains no state. Do not use it to find limits.
                if "issue-submission" in path:
                    return dict(workflow_runs=[dict(execution(n), path=ISSUE_WORKFLOW, event="issues")
                                               for n in range(26, 26+WINDOW)])
                return dict(workflow_runs=[execution(5)])
            n = int(path.split("/")[2])
            if path == f"actions/runs/{n}":
                return dict(execution(n, "failure"), path=ISSUE_WORKFLOW, event={24: "issues", 25: "schedule", 26: "workflow_dispatch"}[n])
            self.assertIn(n, (24, 25, 5))
            if raw:
                return state_zip(dict(IDENTITY, run=n, timestamp=NOW, cooldown=NOW+n, cursor=n,
                                      history=dict(sync=n), queue=[n]), COOLDOWN if n in (24, 25) else STATE)
            return dict(artifacts=[dict(id=n, name="discovery-state", expired=False,
                                        size_in_bytes=100, workflow_run=dict(id=n))])
        result = restore(api, IDENTITY, NOW, 6)
        self.assertEqual(result["cooldown"], NOW+25)
        self.assertEqual((result["cursor"], result["history"], result["queue"]), (5, dict(sync=5), [5]))

    def test_restore(self):
        runs = [execution(9), execution(8), execution(7, "failure"), execution(6), execution(5)]
        runs[1]["run_attempt"] = 2
        runs[-1]["head_branch"] = "fork"
        rows = {}
        for run in runs:
            n = run["id"]
            rows[n] = dict(IDENTITY, run=n, timestamp=NOW, cooldown=NOW+n, queue=[], cursor=n)
        def api(path, raw=False):
            if path.startswith("actions/artifacts?"):
                return dict(artifacts=[])
            if raw:
                return state_zip(rows[int(path.split("/")[2])], STATE)
            if "workflows" in path:
                return {"workflow_runs": list(reversed(runs))}
            n = int(path.split("/")[2])
            self.assertIn(n, (6, 7))
            return {"artifacts": [dict(id=n, name="discovery-state", expired=False,
                                       size_in_bytes=100, workflow_run={"id": n})]}
        latest = restore(api, IDENTITY, NOW, 9)
        self.assertEqual((latest["cursor"], latest["cooldown"]), (6, NOW+7))
        for key in ("policy", "tool"):
            self.assertEqual(restore(api, dict(IDENTITY, **{key:"moved"}), NOW, 9)["cursor"], 0)
        rows[6]["base"] = HEAD
        self.assertEqual(restore(api, IDENTITY, NOW, 9)["cursor"], 0)
        self.assertEqual(restore(api, IDENTITY, NOW+MAX_AGE+1, 9)["cursor"], 0)
        self.assertEqual(restore(lambda _: {"workflow_runs": [], "artifacts": []}, IDENTITY, NOW, 9)["queue"], [])

    def test_manual_run_cannot_advance_production_checkpoint(self):
        def api(path, raw=False):
            if path.startswith("actions/artifacts?"):
                return dict(artifacts=[])
            if "workflows/" in path:
                return dict(workflow_runs=[dict(execution(5), event="workflow_dispatch"), execution(4)])
            n = int(path.split("/")[2])
            if raw:
                obj = dict(IDENTITY, run=n, timestamp=NOW, cooldown=NOW+n, queue=[dict(id=str(n))],
                           cursor=n, evaluated={str(n): NOW+n})
                return state_zip(obj, STATE)
            return dict(artifacts=[dict(id=n, name="discovery-state", expired=False,
                                        size_in_bytes=100, workflow_run=dict(id=n))])
        result = restore(api, IDENTITY, NOW, 6)
        self.assertEqual((result["cursor"], result["queue"], result["evaluated"], result["cooldown"]),
                         (4, [{"id": "4"}], {"4": NOW+4}, NOW+5))

    def test_manual_burst_does_not_hide_scheduled_checkpoint(self):
        from discovery_state import WINDOW
        def api(path, raw=False):
            if path.startswith("actions/artifacts?"):
                return dict(artifacts=[])
            if "workflows/" in path:
                if "event=schedule" in path:
                    return dict(workflow_runs=[execution(1)])
                return dict(workflow_runs=[dict(execution(n), event="workflow_dispatch")
                                           for n in range(2, WINDOW+2)])
            n = int(path.split("/")[2])
            if raw:
                return state_zip(dict(IDENTITY, run=n, timestamp=NOW, cooldown=NOW+n,
                                      queue=[dict(id=str(n))], cursor=n), STATE)
            return dict(artifacts=[dict(id=n, name="discovery-state", expired=False,
                                        size_in_bytes=100, workflow_run=dict(id=n))])
        result = restore(api, IDENTITY, NOW, WINDOW+2)
        self.assertEqual((result["cursor"], result["queue"], result["cooldown"]),
                         (1, [{"id": "1"}], NOW+WINDOW+1))

    def test_cross_workflow_cooldown(self):
        def api(path, raw=False):
            if path.startswith("actions/artifacts?"):
                return dict(artifacts=[])
            if "workflows/" in path:
                if "test-submission" in path:
                    item = dict(execution(4), event="workflow_dispatch",
                                path=".github/workflows/test-submission.yml")
                    return dict(workflow_runs=[item])
                return dict(workflow_runs=[execution(3), execution(7, "cancelled")])
            if raw:
                n = int(path.split("/")[2])
                obj = dict(IDENTITY, run=n, timestamp=NOW, cooldown=NOW+n, queue=[], cursor=n)
                return state_zip(obj, STATE)
            n = int(path.split("/")[2])
            self.assertIn(n, (3,4))
            return dict(artifacts=[dict(id=n, name="discovery-state", expired=False,
                                        size_in_bytes=100, workflow_run=dict(id=n))])
        result = restore(api, IDENTITY, NOW, 8, True)
        self.assertEqual((result["cursor"], result["cooldown"]), (3, NOW+4))

    def test_reject_invalid_checkpoint(self):
        obj = dict(IDENTITY, run=1, timestamp=NOW, cooldown=0)
        for value, name in [(obj, "../"+STATE), (dict(obj, repo="other"), STATE),
                            (dict(obj, run=2), STATE), (dict(obj, attempt=2), STATE),
                            (dict(obj, timestamp=NOW+1), STATE), (dict(obj, x="x"*STATE_LIMIT), STATE)]:
            with self.assertRaises(ValueError):
                checkpoint(state_zip(value, name), NOW, execution(1), "uuid")

    @patch("discovery_state.time.time", return_value=NOW)
    @patch("discovery_state.subprocess.run")
    def test_pause(self, run, clock):
        for headers, status, pause in [("Retry-After: 80", 1, 80),
            ("X-RateLimit-Remaining: 20\nX-RateLimit-Limit: 100\nX-RateLimit-Reset: "+str(NOW+91), 0, 91)]:
            run.return_value = subprocess.CompletedProcess([], status, (headers+"\n\n{}").encode())
            budget = Budget()
            if status:
                with self.assertRaises(ValueError):
                    budget.api("pulls")
            else:
                self.assertEqual(budget.api("pulls"), {})
            self.assertEqual(budget.cooldown, NOW+pause)
            with self.assertRaises(ValueError):
                budget.charge()
        for b in (Budget(0), Budget(1, NOW)):
            with self.assertRaises(ValueError):
                b.charge()


class History(unittest.TestCase):
    def setUp(self):
        self.pr = proposal()
        self.data = json.dumps({"repository": {"id": RID, "name": "renamed"}}).encode()
        self.actor = OWNER
        self.proof = dict(id=RID)

    def api(self, path):
        if path.startswith("pulls?"):
            return [self.pr]
        if path == "pulls/1":
            return self.pr
        if path == "commits/"+HEAD:
            return dict(sha=HEAD, parents=[dict(sha=BASE)], author=dict(id=BOT),
                        commit=dict(message="title\n\nDiscovery-v1 "+json.dumps(self.proof)))
        if "/files?" in path:
            return [dict(filename="packages/user/renamed.json", status="added", sha=HEAD)]
        if path.startswith("issues/"):
            return [dict(event="labeled", label={"name": "rejected"}, actor={"id": self.actor})]
        self.assertEqual(path, "git/blobs/"+HEAD)
        return dict(encoding="base64", sha=HEAD, size=len(self.data), content=base64.b64encode(self.data))

    def test_quota_after_two_master_updates(self):
        self.pr.update(state="closed", closed_at=WHEN, merged_at=WHEN)
        first, second = "c"*40, "d"*40
        self.pr["head"]["sha"] = second
        original = self.api("commits/"+HEAD)
        original["files"] = self.api("pulls/1/files?per_page=100")
        def api(path):
            if path == "commits/"+HEAD:
                return original
            for sha, parent in ((second, first), (first, HEAD)):
                if path == "commits/"+sha:
                    return dict(sha=sha, parents=[dict(sha=parent), dict(sha=BASE)])
            return self.api(path)

        cfg = dict(load()["submission"], max_issue_prs_per_utc_day=1)
        for issue in (None, 74):
            if issue:
                self.proof["issue"] = issue
                original["commit"] = self.api("commits/"+HEAD)["commit"]
            history = ledger(api, [], {}, BOT, NOW)
            self.assertEqual(remaining(cfg, history, NOW, issue=True), 0 if issue else 1)
            self.assertEqual(remaining(cfg, history, NOW), 3 if issue else 2)
        original["files"][0]["sha"] = BASE
        with self.assertRaisesRegex(ValueError, "submission changed"):
            ledger(api, [], {}, BOT, NOW)
        original["author"]["id"] = OWNER
        with self.assertRaisesRegex(ValueError, "unverified submission origin"):
            ledger(api, [], {}, BOT, NOW)

    def test_closed_issue_pr_keeps_its_origin(self):
        self.pr.update(state="closed", closed_at=WHEN, merged_at=WHEN, body="edited")
        self.proof["issue"] = 58
        cfg = dict(load()["submission"], max_issue_prs_per_utc_day=1)
        history = ledger(self.api, [], {}, BOT, NOW)
        self.assertEqual(remaining(cfg, history, NOW, issue=True), 0)
        self.assertEqual(remaining(cfg, history, NOW), 3)
        ledger(lambda p: [self.pr] if p.startswith("pulls?") else self.fail(p), [], history, BOT, NOW)
        for bad in (dict(issue=True), dict(issue=0), dict(id="999")):
            with patch.dict(self.proof, bad), self.assertRaises(ValueError):
                ledger(self.api, [], {}, BOT, NOW)

    def test_rebuild(self):
        history = ledger(self.api, [], {}, BOT, NOW)
        policy = load()
        self.assertEqual(eligible(policy, RID, NOW, history), "open")
        self.assertEqual(eligible(policy, "124", NOW, history), "eligible")
        self.assertEqual(remaining(policy["submission"], history, NOW), 2)
        self.pr.update(state="closed", closed_at=WHEN, labels=[{"name": "rejected"}])
        updated = ledger(self.api, [], history, BOT, NOW+DAY)
        self.assertEqual(updated, ledger(self.api, [], {}, BOT, NOW+DAY))
        self.assertEqual(eligible(policy, RID, NOW+40*DAY, updated), "rejected")
        self.actor = BOT
        with self.assertRaises(ValueError):
            record(self.api, self.pr, BOT)
        self.pr.update(labels=[], merged_at=WHEN)
        self.assertEqual(eligible(policy, RID, NOW, ledger(self.api, [], {}, BOT, NOW)), "merged or removed")

    def test_community_and_missing_evidence(self):
        self.pr["user"].update(type="User", id=OWNER)
        item = record(self.api, self.pr, BOT)
        self.assertFalse(item["bot"])
        self.assertEqual(item["ids"], [RID])
        self.data = b"not JSON"
        history = {}
        with self.assertRaises(ValueError):
            ledger(self.api, [], history, BOT, NOW)
        self.assertFalse(history["complete"])
        self.pr.update(state="closed", closed_at=WHEN)
        self.assertTrue(record(self.api, self.pr, BOT)["invalid"])
        self.pr["changed_files"] += 1
        with self.assertRaises(ValueError):
            record(self.api, self.pr, BOT)

    def test_tool_upgrade_reuses_only_reconciled_pr_facts(self):
        self.pr.update(state="closed", closed_at=WHEN, created_at="2026-12-14T00:00:00Z")
        history = ledger(self.api, [], {}, BOT, NOW)
        saved = dict(IDENTITY, run=5, tool="previous", timestamp=NOW, cooldown=0, cursor=24,
                     history=history, queue=[dict(id=RID)], evaluated={RID: NOW+DAY}, cache={"old": 1})
        run = execution(5)

        def api(path, raw=False):
            if path.startswith("actions/artifacts?"):
                return dict(artifacts=[])
            if "workflows/" in path:
                return dict(workflow_runs=[run])
            if raw:
                return state_zip(saved, STATE)
            return dict(artifacts=[dict(id=5, name="discovery-state", expired=False, size_in_bytes=100,
                                        workflow_run=dict(id=5))])

        def restored():
            return restore(api, IDENTITY, NOW, 6)

        state = restored()
        self.assertEqual((state["cursor"], state["queue"]), (0, []))
        self.assertNotIn("evaluated", state)
        self.assertNotIn("cache", state)
        cached = state["history"]
        self.assertNotIn("sync", cached)
        self.assertFalse(cached.get("complete"))
        # Replay all list pages. Unchanged closed PRs cost no detail or blob requests.
        with patch("discovery_state.PAGE_SIZE", 1):
            pages = []
            def listing(path):
                self.assertTrue(path.startswith("pulls?"), path)
                pages.append(path)
                return [self.pr] if len(pages) == 1 else []
            result = ledger(listing, ["987"], cached, BOT, NOW+DAY)
        self.assertEqual(len(pages), 2)
        self.assertEqual(result["records"], history["records"])
        self.assertEqual(result["known"], ["987"])
        self.assertTrue(result["complete"])

        self.pr.update(state="open", closed_at=None)
        refreshed = ledger(self.api, [], restored()["history"], BOT, NOW+DAY)
        self.assertEqual(refreshed, ledger(self.api, [], {}, BOT, NOW+DAY))
        for obj, change in ((saved, dict(policy="changed")), (history, dict(complete=False)),
                            (run, dict(event="workflow_dispatch")), (run, dict(conclusion="failure"))):
            with self.subTest(change=change), patch.dict(obj, change):
                self.assertNotIn("history", restored())

    def test_partial_resume(self):
        history = {}
        old = self.pr.copy()
        self.pr["created_at"] = "2026-12-14T00:00:00Z"
        self.pr.update(state="closed", closed_at=WHEN)
        def interrupted(path):
            if path.startswith("pulls?"):
                return [self.pr, dict(old, number=2)]
            if path == "pulls/2":
                raise ValueError("paused")
            return self.api(path)
        with self.assertRaises(ValueError):
            ledger(interrupted, [], history, BOT, NOW)
        self.assertEqual(list(history["records"]), ["1"])
        self.assertFalse(history["complete"])
        resumed = ledger(lambda p: [self.pr] if p.startswith("pulls?") else self.fail(p),
                         [], history, BOT, NOW)
        self.assertTrue(resumed["complete"])
