"""Exercise the actual scan, review and separate read-only report without GitHub."""
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import datetime
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import comparison
import discover
from policy import load, parse
from test_quality import fixture
from test_submit import BASE, simulated_env


def candidate(rid, count):
    plan = fixture()
    sample = plan["sample"]
    sample["repository"].update(id=rid, name="tool"+rid)
    sample.update(topics=["file-sync", "cli"], description="File sync without ads")
    package = parse(plan["package"])
    package.update(repository=sample["repository"], category_id="cli", tags=[], description=sample["description"])
    plan.update(id=rid, name="test/tool"+rid, package=json.dumps(package), definition="d"*64)
    obs = dict(repository_id=rid, created_at="2020-01-01T00:00:00Z", observed_at=sample["observed_at"],
               releases=[dict(release_id=r["release_id"], assets=[
                   dict(asset_id=x["asset_id"], download_count=count) for x in r["assets"]])
                   for r in sample["releases"]])
    return plan, obs


class ComparisonTests(unittest.TestCase):
    def exercise(self, classification, quality, missing=False, broken=False, conflict=False):
        cfg = load()
        cfg["classification"]["mode"] = classification
        cfg["quality"]["mode"] = quality
        cfg["submission"].update(test_ids=[], dry_run=False)
        cfg["discovery"].update(max_search_pages_per_run=1, categories={"cli": "cli"})
        history = dict(complete=True, known=[], records={})
        plans = dict(zip(("101", "102"), (candidate("101", 0), candidate("102", 100))))
        if conflict:
            plans["102"][0]["sample"]["topics"].append("video-player")
        now = int(datetime.fromisoformat("2026-12-20T11:12:00+00:00").timestamp())
        old = dict(catalog_id="catalog", revision=9, categories=[], packages=[])
        calls = []

        def cli(tool, req, budget):
            calls.append(req["mode"])
            if req["mode"] == "search":
                return dict(search=[dict(name=p["name"], id=rid, license="MIT", topics=["cli"], stars=500)
                                    for rid, (p, _) in plans.items()])
            if req["mode"] == "replay":
                return deepcopy(plans[req["samples"][0]["repository"]["id"]][0])
            self.assertEqual(req.get("quality", False), quality == "report")
            plan, obs = plans[req["repositories"][0][-3:]]
            if req.get("quality") and not missing:
                return dict(plan, observation=obs)
            return plan

        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            previous = folder/"previous"
            previous.write_text(json.dumps(old))
            env = simulated_env()
            env.update(GITHUB_RUN_NUMBER="2", GITHUB_EVENT_NAME="schedule", TEST_ID="",
                       GITHUB_WORKFLOW_REF=discover.REPO+"/"+discover.WORKFLOW+"@"+discover.HEAD,
                       GITHUB_OUTPUT=str(folder/"output"), GITHUB_STEP_SUMMARY=str(folder/"summary"))
            with (patch.dict(os.environ, env), patch("discover.WORK", folder), patch("discover.TEMP", folder),
                  redirect_stdout(io.StringIO()), patch("discover.time.time", return_value=now),
                  patch("discover.git", return_value=BASE), patch("discover.remote", return_value=BASE),
                  patch("discover.command"), patch("discover.acquire"), patch("discover.restore", return_value={}),
                  patch("discover.snapshot", return_value=("sha", previous, old)),
                  patch("discover.ledger", return_value=history), patch("discover.cli", side_effect=cli),
                  patch("discover.recheck", return_value={"bytes": 300}), patch("comparison.load", return_value=cfg)):
                discover.scan(folder, cfg)
                scan = (folder/discover.STATE).read_bytes()
                discover.finalize(folder, cfg)
                report = parse((folder/discover.REPORT).read_bytes())
                self.assertEqual([p["id"] for p in report["plans"]], ["101", "102"])
                self.assertTrue((folder/"output").read_text().startswith("ready=true"))
                frozen = (report, parse((folder/discover.STATE).read_bytes()), calls)
                if not discover.reporting(cfg):
                    self.assertFalse((folder/"comparison-input.json").exists())
                    return frozen, None
                # The comparison job receives scan state, not the later submission checkpoint.
                (folder/discover.STATE).write_bytes(scan)
                original = {p: p.read_bytes() for p in folder.iterdir() if p.name != "summary"}
                if broken:
                    with patch("comparison.classify", side_effect=ValueError), self.assertRaises(ValueError):
                        comparison.main(folder)
                    self.assertFalse((folder/"comparison.json").exists())
                    result = None
                else:
                    comparison.main(folder)
                    result = parse((folder/"comparison.json").read_bytes())
                    self.assertNotIn("plans", result)
                    self.assertNotIn("pool", result)
                    self.assertEqual(result["actual"], ["101", "102"])
                self.assertEqual(original, {p: p.read_bytes() for p in original})
                return frozen, result

    def test_no_live_plan_changes(self):
        baseline, _ = self.exercise("off", "off")
        for c, q in (("off", "report"), ("report", "off"), ("report", "report")):
            with self.subTest(classification=c, quality=q):
                current, result = self.exercise(c, q)
                self.assertEqual(current, baseline)
                self.assertEqual("shadow" in result["decisions"][0], c == "report")
                self.assertEqual("metadata" in result["decisions"][0], c != "off")
                if c == "report":
                    self.assertEqual(result["decisions"][0]["shadow"]["category"], "transfer")
                if q == "report":
                    self.assertEqual(result["suggested"][0], "102")
                    self.assertEqual(result["ranking"][1]["quality"]["total"], 95)
                else:
                    self.assertNotIn("ranking", result)

    def test_missing_and_failed_comparison_do_not_block_review(self):
        baseline, _ = self.exercise("off", "off")
        current, result = self.exercise("report", "report", missing=True)
        self.assertEqual(current, baseline)
        self.assertEqual(result["missing_observations"], ["101", "102"])
        self.assertNotIn("ranking", result)
        self.assertEqual(self.exercise("report", "report", broken=True)[0], baseline)

    def test_quality_rank_cannot_resolve_classification_conflict(self):
        baseline, _ = self.exercise("off", "off", conflict=True)
        current, result = self.exercise("report", "report", conflict=True)
        self.assertEqual(current, baseline)
        self.assertEqual(result["classification_pending"], ["102"])
        self.assertEqual(result["decisions"][1]["shadow"]["reason"], "conflict")
        self.assertEqual(result["suggested"][0], "102")
        self.assertEqual(result["ranking"][1]["comparison"]["additional"], [])

    def test_migration_preserves_approved_catalog(self):
        reference = parse(comparison.REFERENCE.read_bytes())
        rid, prior = next((key, value) for key, value in reference.items()
                          if value["previous"] == value["category_id"])
        item = dict(repository=dict(id=rid), name=prior["name"], category_id=prior["previous"], tags=["custom"])
        live = dict(categories=[dict(id=k) for k in comparison.dictionary()["categories"]], packages=[item])
        self.assertEqual(comparison.migrated_catalog(live), live)
        legacy = dict(categories=[], packages=[item])
        self.assertEqual(comparison.migrated_catalog(legacy), legacy)
        untagged = dict(legacy, packages=[dict(item, tags=[])])
        self.assertEqual(comparison.migrated_catalog(untagged)["packages"][0]["tags"], prior["tags"])

    def test_workflow_isolation(self):
        workflow = (comparison.ROOT.parent/".github/workflows/discover.yml").read_text()
        compare, submit = workflow.split("  compare:\n", 1)[1].split("  submit:\n", 1)
        review = workflow.split("  review:\n", 1)[1].split("  compare:\n", 1)[0]
        status = review.index("python3 automation/discover.py status")
        for artifact in ("discovery-state", "discovery-report"):
            self.assertLess(review.index("name: " + artifact), status)
        self.assertNotIn("continue-on-error", review + compare)
        self.assertIn("needs.review.result == 'success'", compare)
        self.assertIn("needs.review.result == 'success'", submit)
        self.assertIn("::error title=Discovery comparison failed", compare)
        self.assertIn("contents: read", compare)
        self.assertIn("persist-credentials: false", compare)
        for token in ("secrets.", "APP_TOKEN", ": write", "environment:", "create-github-app-token"):
            self.assertNotIn(token, compare)
        self.assertIn("needs: review", submit)
        self.assertNotIn("comparison", submit)
