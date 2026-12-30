"""Run both sides of the discovery checkpoint without GitHub or the CLI."""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import discover
from policy import load, parse
from test_submit import BASE, simulated_env


class Recovery(unittest.TestCase):
    def test_scheduled_status_differentiates_empty_search_from_run_17(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            summary = folder/"summary"
            with patch("discover.WORK", folder), patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(summary)):
                report = dict(counts=dict(input=0, inspected=0), observed=100, remaining=378, cooldown=0)
                discover.save_report(report)
                discover.check_batch()
                self.assertFalse(summary.exists())
                for counts, reason in ((dict(incomplete=1, incomplete_pages=1), "Search page incomplete"),
                                       (dict(cooldown=1), "API cooldown"),
                                       (dict(incomplete=1), "verification incomplete")):
                    report.update(counts=counts, cooldown=150 if counts.get("cooldown") else 0)
                    discover.save_report(report)
                    with self.subTest(reason=reason), redirect_stdout(io.StringIO()) as out:
                        with self.assertRaises(SystemExit) as failure:
                            discover.check_batch()
                        self.assertEqual(failure.exception.code, 1)
                        self.assertIn(reason, out.getvalue())
                        self.assertIn(reason, summary.read_text())
                        self.assertEqual(parse((folder/discover.REPORT).read_bytes()), report)

    def test_single_slot_inspects_overdue_retry_before_new_candidate(self):
        from candidates import DAY
        from time import time
        now = int(time())
        policy = load()
        policy["classification"]["mode"] = "off"
        policy["discovery"].update(max_search_pages_per_run=1, categories={"cli": "cli"})
        records = {str(i): dict(open=True, bot=True, created=now, ids=[]) for i in range(2)}
        history = dict(complete=True, known=[], records=records)
        for mode in ("off", "report"):
            policy["quality"]["mode"] = mode
            for deferred in (False, True):
                seen = []
                def cli(tool, req, budget):
                    if req["mode"] == "search":
                        return dict(search=[dict(id="2", name="test/tool2", license="MIT", stars=500, topics=["cli"])])
                    name = req["repositories"][0]
                    seen.append(name)
                    if deferred and name == "test/tool1":
                        return dict(status="deferred")
                    return dict(id=name[-1], name=name, sample=dict(license="MIT", topics=["cli"]),
                                status="manual", package="{}")
                state = dict(history=history, queue=[dict(id="1", name="test/tool1", stars=500, due=now-DAY)])
                with self.subTest(mode=mode, deferred=deferred), patch("discover.cli", side_effect=cli):
                    rows, _ = discover.collect(None, policy, discover.Budget(), state, now, [])
                    self.assertEqual(seen, ["test/tool1", "test/tool2"] if deferred else ["test/tool1"])
                    self.assertEqual([row["id"] for row in rows], ["2" if deferred else "1"])

    def exercise(self, mode, scenario, event="schedule"):
        policy = load()
        policy["submission"].update(test_ids=[], dry_run=False)
        policy["classification"]["mode"] = "off"
        policy["quality"]["mode"] = mode
        policy["discovery"].update(max_search_pages_per_run=2, categories={"cli": "cli"})
        history = dict(complete=True, known=[], records={})
        catalog = dict(catalog_id="catalog", revision=2, packages=[], categories=[dict(id="cli")])
        candidates = [dict(id=rid, name="test/tool"+rid, license="MIT", stars=500, topics=["cli"])
                      for rid in ("1", "2")]
        searches = 0

        def cli(tool, req, budget):
            nonlocal searches
            if req["mode"] == "search":
                searches += 1
                if searches == 2:
                    if scenario == "search-error":
                        raise OSError
                    return {"partial": scenario == "partial"}
                return dict(search=candidates)
            rid = req["repositories"][0][-1]
            if scenario == "deferred" and rid == "1":
                return dict(status="deferred")
            if scenario == "inspect-error" and rid == "2":
                raise subprocess.TimeoutExpired("inspect", 1)
            if scenario == "rate-limit":
                budget.cooldown = budget.deadline
                return dict(status="deferred")
            if scenario == "pending":
                budget.left = 60
            return dict(id=rid, name="test/tool"+rid, sample=dict(license="MIT", topics=["cli"]),
                        status="manual", package="{}", observation={})

        def propose(tool, row, *args):
            return dict(id=row["id"], name=row["name"], definition="d"*64)

        def recheck(tool, plan, previous, budget):
            if scenario == "all-deferred" or scenario == "one-deferred" and plan["id"] == "1":
                discover.verify_evidence({"status": "deferred"}, plan)
            if plan["id"] == "2":
                if scenario == "verify-error":
                    raise ValueError
                if scenario == "verify-timeout":
                    raise subprocess.TimeoutExpired("verify", 1)
                if scenario == "budget":
                    budget.left = discover.SUBMISSION_RESERVE
            return {"bytes": 400}

        def rank(plans, *args):
            for n, item in enumerate(plans, 1):
                item.update(selection="selected", comparison=dict(additional=[]), rank=n, original_rank=n,
                            quality=dict(grade="priority", total=90, interval=[90, 90], parts={}, missing=[]))
            return plans

        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            previous = folder/"previous"
            previous.write_bytes(b"{}")
            env = simulated_env()
            env.update(GITHUB_RUN_NUMBER="2", GITHUB_EVENT_NAME=event, TEST_ID="",
                       GITHUB_WORKFLOW_REF=discover.REPO+"/"+discover.WORKFLOW+"@"+discover.HEAD,
                       GITHUB_OUTPUT=str(folder/"output"), GITHUB_STEP_SUMMARY=str(folder/"summary"))
            with (patch.dict(os.environ, env), patch("discover.WORK", folder), patch("discover.TEMP", folder),
                  redirect_stdout(io.StringIO()),
                  patch("discover.git", return_value=BASE), patch("discover.remote", return_value=BASE),
                  patch("discover.command"), patch("discover.acquire"), patch("discover.restore", return_value={}),
                  patch("discover.snapshot", return_value=("sha", previous, catalog)),
                  patch("discover.ledger", return_value=history), patch("discover.cli", side_effect=cli),
                  patch("discover.proposal", side_effect=propose), patch("discover.recheck", side_effect=recheck),
                  patch("discover.select", side_effect=rank)):
                discover.scan(folder, policy)
                self.assertEqual([x["id"] for x in parse((folder/discover.STATE).read_bytes())["queue"]], ["1", "2"])
                discover.finalize(folder, policy)
                counts = parse((folder/discover.REPORT).read_bytes())["counts"]
                if counts.get("incomplete") or counts.get("cooldown"):
                    with redirect_stdout(io.StringIO()) as notices, self.assertRaises(SystemExit) as failure:
                        discover.check_batch()
                    self.assertEqual(failure.exception.code, 1)
                    self.assertIn("::error title=Discovery incomplete::", notices.getvalue())
                    self.assertIn("No submission", (folder/"summary").read_text())
                else:
                    discover.check_batch()
            state = parse((folder/discover.STATE).read_bytes())
            report = parse((folder/discover.REPORT).read_bytes())
            outputs = (folder/"output").read_text().splitlines()
            self.assertEqual(outputs[1:], ["compare=true"] if mode == "report" else [])
            ready = outputs[0]
            return state, report, ready

    def test_manual_review_never_authorizes_submission(self):
        for mode in ("off", "report", "active"):
            state, report, ready = self.exercise(mode, "pending", "workflow_dispatch")
            self.assertEqual([row["id"] for row in report["plans"]], ["1"])
            self.assertEqual(ready, "ready=false")

    def test_interrupted_batch_keeps_each_candidate_once(self):
        for mode in ("off", "report", "active"):
            for scenario in ("partial", "search-error", "inspect-error", "rate-limit",
                             "verify-error", "verify-timeout", "budget", "all-deferred"):
                with self.subTest(mode=mode, scenario=scenario):
                    state, report, ready = self.exercise(mode, scenario)
                    self.assertTrue(report["counts"]["incomplete"])
                    self.assertNotIn("last_success", state)
                    self.assertEqual((report["plans"], ready), ([], "ready=false"))
                    self.assertEqual([x["id"] for x in state["queue"]], ["1", "2"])
                    self.assertEqual(state["evaluated"], {})
                    if scenario == "rate-limit":
                        self.assertGreater(state["cooldown"], state["timestamp"])

    def test_recheck_defers_only_unavailable_repository_and_preserves_queue(self):
        for mode in ("off", "report", "active"):
            with self.subTest(mode=mode):
                state, report, ready = self.exercise(mode, "one-deferred")
                self.assertEqual([p["id"] for p in report["plans"]], ["2"])
                self.assertEqual(report["counts"]["recheck_deferred"], 1)
                self.assertEqual(ready, "ready=true")
                self.assertEqual(set(state["evaluated"]), {"2"})
                self.assertEqual([p["id"] for p in state["queue"]], ["1"])
                self.assertGreater(state["queue"][0]["due"], state["timestamp"])

    def test_local_deferral_and_uninspected_tail_do_not_block_verified_plan(self):
        for mode in ("off", "report", "active"):
            for scenario, kept, selected in (("deferred", "1", "2"), ("pending", "2", "1")):
                with self.subTest(mode=mode, scenario=scenario):
                    state, report, ready = self.exercise(mode, scenario)
                    self.assertEqual([x["id"] for x in state["queue"]], [kept])
                    self.assertEqual(set(state["evaluated"]), {selected})
                    self.assertEqual([x["id"] for x in report["plans"]], [selected])
                    self.assertEqual(report["counts"][scenario], 1)
                    self.assertFalse(report["counts"].get("incomplete"))
                    self.assertEqual(state["last_success"], state["timestamp"])
                    self.assertEqual(ready, "ready=true")
