import json
import unittest

from quality import read_quality, MAX_COUNTER, MAX_QUALITY


class ObservationTests(unittest.TestCase):
    def test_identity_and_counter(self):
        sample = dict(repository=dict(id="1"), observed_at="2026-12-20T00:00:00Z",
                      releases=[dict(release_id="2", complete=True, assets=[dict(asset_id="3")])])
        asset = dict(asset_id="3")
        row = dict(repository_id="1", observed_at=sample["observed_at"],
                   releases=[dict(release_id="2", assets=[asset])])
        def body():
            return json.dumps(dict(version=1, rows=[row])).encode()
        self.assertEqual(row, read_quality(body(), sample))
        asset["download_count"] = 0
        self.assertEqual(row, read_quality(body(), sample))
        for data in (body().replace(b'"1"', b'"4"'), body().replace(b'"2"', b'"4"'),
                     body().replace(b'"3"', b'"4"'), b'{"version":1,"version":1}',
                     b' ' * (MAX_QUALITY + 1)):
            with self.assertRaises(ValueError):
                read_quality(data, sample)
        for value in (True, -1, MAX_COUNTER + 1, 1.5, "3"):
            asset["download_count"] = value
            with self.assertRaises(ValueError):
                read_quality(body(), sample)

    def test_original_text(self):
        from discover import proposal, decide
        from policy import load
        cfg = load()
        cfg["classification"]["mode"] = "off"
        from unittest.mock import patch
        for text in ("", "上游简介", "Long upstream description " * 10):
            row = dict(id="1", category="development", conflict=False, sample=dict(description=text, topics=["developer-tools"]))
            row["class_proof"] = decide(cfg, row["sample"])[1]
            result = dict(status="ready", id="1", package=json.dumps(dict(description=text, category_id="development")))
            with patch("discover.cli", return_value=result) as cli:
                plan = proposal(None, row, {"description": "翻译"}, [], cfg, None)
                self.assertEqual(plan["origin"], "upstream")
                self.assertNotIn("description", cli.call_args.args[1])
                row["category"] = None
                self.assertIsNone(proposal(None, row, {"category_id": "ai"}, [], cfg, None))


def fixture():
    releases = []
    reviews = []
    for n in range(1, 5):
        key = str(n)
        assets = [dict(asset_id=str(n*10 + i), name=f"tool-{i}", sha256="a"*64) for i in range(3)]
        releases.append(dict(release_id=key, complete=True, assets=assets,
                             published_at=f"2026-12-{21-n}T00:00:00Z"))
        for pid, asset in zip(("client", "server"), assets):
            reviews.append(dict(id=pid, release_id=key, target_id=asset["asset_id"],
                                hit_ids=[asset["asset_id"]], missing=[], extra=[]))
    repo = dict(id="101", name="tool", owner="test")
    sample = dict(repository=repo, license="MIT", releases=releases, observed_at="2026-12-20T11:12:00Z")
    package = dict(repository=repo, category_id="transfer", tags=["file-sync"],
                   profiles=[dict(id=p, os="windows", arch="amd64", product=p) for p in ("client", "server")])
    return dict(id="101", sample=sample, status="ready", aggregate={"bytes": 300}, reviews=reviews,
                package=json.dumps(package))


class QualificationTests(unittest.TestCase):
    def test_exclusions(self):
        from policy import load
        from quality import qualified_assets
        cfg = load()
        history = dict(known=[], records={}, complete=True)
        for bad in (dict(history, complete=False), dict(history, known=["101"])):
            with self.assertRaises(ValueError):
                qualified_assets(fixture(), cfg, bad, 0)
        for field in ("archived", "fork", "private", "partial"):
            plan = fixture()
            plan["sample"][field] = True
            with self.assertRaises(ValueError):
                qualified_assets(plan, cfg, history, 0)
        for hits in ([], ["10", "11"]):
            plan = fixture()
            plan["reviews"][0]["hit_ids"] = hits
            with self.assertRaises(ValueError):
                qualified_assets(plan, cfg, history, 0)
        self.assertEqual(qualified_assets(fixture(), cfg, history, 0)["1"], {"10", "11"})


class ScoreTests(unittest.TestCase):
    def setUp(self):
        from policy import load
        self.cfg = load()["quality"]

    def test_tiers(self):
        from quality import grade, tier, score
        from policy import validate_quality
        for key in ("maintenance", "age", "downloads", "cadence"):
            for cutoff, expected in self.cfg[key].items():
                value = int(cutoff)
                self.assertEqual(tier(self.cfg, key, value), expected)
                self.assertLess(tier(self.cfg, key, value + (1 if key == "maintenance" else -1)), expected)
        self.assertEqual([grade(self.cfg, n) for n in (64, 65, 79, 80)],
                         ["observe", "regular", "regular", "priority"])
        self.assertEqual(score(self.cfg, 30, 365, 1000, 4, 8, 8)["total"], 100)
        self.assertEqual(score(self.cfg, 366, 0, 0, 1, 2, 3)["parts"]["digest"], 10)
        with self.assertRaises(ValueError):
            validate_quality(dict(self.cfg, age={"365": 20, "30": 20}))

    def test_utc(self):
        from quality import observed, age_days
        now = 86400
        self.assertEqual(age_days(observed("1970-01-01T00:00:00Z", now), now), 1)
        self.assertEqual(age_days(observed("1970-01-01T23:59:59Z", now), now), 0)
        self.assertIsNone(observed("1970-01-02T00:00:01Z", now))


    def test_representatives(self):
        from datetime import datetime
        from pathlib import Path
        from policy import load
        from quality import evaluate
        samples = json.loads((Path(__file__).parent / "testdata/score_samples.json").read_bytes())
        now = int(datetime.fromisoformat(samples["observed_at"].replace("Z", "+00:00")).timestamp())
        history = dict(known=[], records={}, complete=True)
        for case in samples["pre_admission"]:
            plan = fixture()
            releases = []
            for pos, rel in enumerate(plan["sample"]["releases"]):
                day = 20 - min(pos, case["days"] - 1)
                rel["published_at"] = f"2026-12-{day}T00:00:00Z"
                counts = [0, case["history"][pos - 1] if pos else 999999, 9999999]
                assets = [dict(asset_id=a["asset_id"], download_count=n)
                          for a, n in zip(rel["assets"], counts)]
                releases.append(dict(release_id=rel["release_id"], assets=assets))
            plan["observation"] = dict(repository_id="101", observed_at=samples["observed_at"],
                                       created_at=case["created"] + "T00:00:00Z", releases=releases)
            result = evaluate(plan, load(), history, now)
            self.assertEqual(result["total"], case["total"])
            self.assertEqual(list(result["parts"].values()), case["expected"])
            self.assertEqual(result["matches"], 8)
        releases[2]["assets"][0].pop("download_count")
        plan["observation"]["created_at"] = "2099-01-01T00:00:00Z"
        result = evaluate(plan, load(), history, now)
        self.assertIsNone(result["total"])
        self.assertEqual(result["interval"], [48, 93])
        self.assertEqual(result["grade"], "manual")


    def test_peers(self):
        from quality import compare, rank_key
        from policy import dictionary
        package = json.loads(fixture()["package"])
        package["tags"].append("cli")
        package["profiles"].extend([dict(os="darwin", arch="universal"), dict(os="linux", arch="any")])
        peers = [dict(repository=dict(id=str(n)), category_id="transfer", tags=["file-sync"],
                      profiles=[dict(os="windows", arch="amd64")]) for n in (10, 9, 2, 1)]
        peers[0]["profiles"].append(dict(os="darwin", arch="arm64"))
        peers.append(dict(repository=dict(id="3"), category_id="transfer", tags=["file-transfer", "cli"]))
        purposes = dictionary()["purposes"]
        stats = compare(package, dict(packages=peers), purposes)
        self.assertEqual([x["id"] for x in stats["peers"]], ["1", "2", "9"])
        self.assertEqual(stats["additional"], [("client","darwin","amd64"), ("server","windows","amd64")])
        self.assertEqual(compare(package, dict(packages=peers[-1:]), purposes)["additional"], [])
        rows = [dict(id=i, quality=dict(total=80), comparison=stats, star_band=band)
                for i, band in (("10", False), ("2", None), ("22", True))]
        self.assertEqual([x["id"] for x in sorted(rows, key=rank_key)], ["22", "2", "10"])

    def test_pool(self):
        from policy import load
        from quality import capacity, select, reschedule
        from candidates import DAY, rotate
        from collections import Counter
        from unittest.mock import patch
        cfg = load()
        cfg["quality"]["mode"] = "active"
        self.assertEqual([capacity(k, cfg["quality"]) for k in range(4)], [0, 2, 4, 6])
        early = dict(id="101", first_seen=1, name="a/b", stars=500)
        state = dict(queue=[early] + [dict(id=str(i), name="a/b", stars=500, topics=["cli"]) for i in range(1,101)])
        batch = rotate(cfg["discovery"], state, lambda q: {}, set(), Counter(), 1800000000, fair=True)
        self.assertEqual((batch[0], len(batch), len(state["queue"])), (early, 100, 101))
        plans = [dict(fixture(), id=str(i)) for i in range(4)]
        values = [dict(grade=grade, total=n) for grade, n in
                  (("observe", 64), ("regular", 65), ("priority", 83), ("manual", None))]
        with patch("quality.evaluate", side_effect=values):
            selected = select(plans, cfg, {}, 10, {"packages": []}, 1)
        self.assertEqual([p["id"] for p in selected], ["2"])
        state = dict(evaluated={}, queue=[])
        for plan in plans:
            reschedule(state, plan, dict(id=plan["id"]), 10, cfg["quality"])
        self.assertEqual(state["queue"], [{"id": "1"}])
        self.assertEqual(state["evaluated"], {"0": 10 + 7*DAY})


class LimitTests(unittest.TestCase):
    def test_budget_and_report(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import discover
        budget = discover.Budget(95, 1140)
        self.assertTrue(discover.can_expand(budget, 1, 1, 1000))
        self.assertFalse(discover.can_expand(budget, 1, 1, 1001))
        budget.left -= 1
        self.assertFalse(discover.can_expand(budget, 1, 1, 1000))
        budget.left += 1
        budget.cooldown = 1001
        self.assertFalse(discover.can_expand(budget, 1, 1, 1000))
        with tempfile.TemporaryDirectory() as d, patch("discover.WORK", Path(d)):
            report = dict(plans=[dict(media=["x" * discover.MAX_REPORT], evidence="keep")],
                          pool=[], decisions=[])
            discover.save_report(report)
            dest = Path(d) / discover.REPORT
            self.assertEqual(json.loads(dest.read_bytes())["plans"], [{"evidence": "keep"}])
            dest.unlink()
            report["plans"][0]["evidence"] = "x" * discover.MAX_REPORT
            with self.assertRaises(ValueError):
                discover.save_report(report)
            self.assertFalse(dest.exists())

    def test_ranked_scan_and_replay(self):
        import discover
        from policy import load
        from unittest.mock import patch
        from datetime import datetime
        cfg = load()
        cfg["submission"].update(dry_run=False, test_ids=[])
        cfg["quality"]["mode"] = cfg["classification"]["mode"] = "active"
        seed = fixture()
        sample = seed["sample"]
        sample["topics"] = ["file-sync"]
        now = int(datetime.fromisoformat(sample["observed_at"].replace("Z", "+00:00")).timestamp())
        obs = dict(repository_id="101", created_at="2020-01-01T00:00:00Z", observed_at=sample["observed_at"],
                   releases=[dict(release_id=r["release_id"], assets=[
                       dict(asset_id=a["asset_id"], download_count=100) for a in r["assets"]])
                       for r in sample["releases"]])
        history = dict(complete=True, known=[], records={})
        state = dict(history=history)
        budget = discover.Budget()
        candidate = dict(name="test/tool", id="101", stars=500)
        package = json.loads(seed["package"])
        package["tags"] = ["file-sync"]
        seed.update(name=candidate["name"], package=json.dumps(package))
        with patch("discover.cli", return_value=dict(seed, observation=obs)) as cli:
            rows, counts = discover.collect(None, cfg, budget, state, now, [candidate])
            self.assertTrue(cli.call_args.args[1]["quality"])
            self.assertEqual(counts["inspected"], 1)
            plan = discover.proposal(None, rows[0], None, [], cfg, budget)
            self.assertEqual(cli.call_args.args[1]["tags"], ["file-sync"])
            chosen = discover.select([plan], cfg, history, now, dict(packages=[]), 1)
            self.assertEqual(chosen[0]["quality"]["total"], 95)
            self.assertTrue(chosen[0]["star_band"])
        for history, remaining in ((dict(history, complete=False), 470), (history, 0)):
            with patch("discover.cli") as cli:
                result, _ = discover.collect(None, cfg, discover.Budget(remaining), dict(history=history),
                                             now, [candidate])
                self.assertFalse(result)
                cli.assert_not_called()

    def test_incomplete_stops_writes(self):
        import discover
        from policy import load
        from unittest.mock import patch
        cfg = load()
        history = dict(complete=True, known=[], records={})
        candidate = dict(name="test/tool", id="101", license="MIT", stars=500)
        state = dict(history=history, queue=[candidate])
        with patch("discover.cli", side_effect=[{"partial": True}, {"status": "deferred"}]):
            rows, counters = discover.collect(None, cfg, discover.Budget(), state, 1800000000, [])
        self.assertEqual(rows, [])
        self.assertEqual(counters["incomplete"], 1)
        self.assertEqual(state["queue"][0]["id"], "101")
        self.assertGreater(state["queue"][0]["due"], 1800000000)
