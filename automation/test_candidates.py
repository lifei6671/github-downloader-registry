import unittest
from collections import Counter
from candidates import DAY, HOUR, defer, eligible, query, remaining, rotate
from policy import load


class Candidates(unittest.TestCase):
    def setUp(self):
        self.policy = load()
        self.cfg = self.policy["discovery"]
        self.now = 1800000000

    def test_pages(self):
        calls = []
        def search(q):
            calls.append(q)
            return {"search": [dict(name="tool/item", id=str(i), stars=500, license="MIT")
                               for i in range(101)]}
        state = {}
        counts = Counter()
        batch = rotate(self.cfg, state, search, set(), counts, self.now)
        self.assertEqual((len(batch), len(state["queue"])), (100, 101))
        self.assertEqual(len(calls), 12)
        self.assertEqual(counts["duplicate"], 11 * 101)
        self.assertLessEqual(max(Counter(q["topic"] for q in calls).values()), 2)
        cursor = state["cursor"]
        self.assertNotEqual(query(self.cfg, 0, self.now), query(self.cfg, cursor, self.now))
        rotate(self.cfg, state, lambda q: {"partial": True}, set(), counts, self.now)
        self.assertEqual(cursor, state["cursor"])
        self.assertEqual(len(state["queue"]), 101)
        rotate(self.cfg, state, lambda q: {}, {"5"}, counts, self.now)
        self.assertEqual(len(state["queue"]), 100)
        self.assertEqual({query(self.cfg, i, self.now)["page"] for i in range(42)}, {1, 2})

    def test_star_gate_precedes_sorting_and_queue_limit(self):
        cfg = dict(self.cfg, max_candidates_per_run=1, max_search_pages_per_run=1)
        def item(rid, stars, updated):
            return dict(id=str(rid), name=f"test/tool{rid}", stars=stars, updated=updated, license="MIT")
        old = item(1, 499, "2026-12-29")
        state = dict(queue=[old, dict(id="2", name="test/missing")])
        valid = item(3, 500, "2026-12-01")
        page = [item(4, 3, "2026-12-30"), item(5, 499, "2026-12-29"), valid]
        counts = Counter()
        batch = rotate(cfg, state, lambda _: dict(search=page), set(), counts, self.now)
        self.assertEqual(batch, [valid])
        self.assertEqual(state["queue"], [valid])
        self.assertEqual(counts["stars"], 4)
        for stars in ("500", None, 500.0):
            with self.subTest(stars=stars):
                self.assertFalse(rotate(cfg, {}, lambda _: dict(search=[dict(valid, stars=stars)]),
                                        set(), Counter(), self.now))
        # A skipped repository may qualify on a subsequent search.
        promoted = dict(old, stars=501)
        self.assertEqual(rotate(cfg, state, lambda _: dict(search=[promoted]), set(), counts, self.now),
                         [promoted])

    def test_new_search_can_disqualify_an_already_queued_retry(self):
        cached = dict(id="1", name="test/tool", license="MIT", stars=500, due=self.now)
        state = dict(queue=[cached])
        search = lambda _: dict(search=[dict(cached, stars=499)])
        self.assertFalse(rotate(self.cfg, state, search, set(), Counter(), self.now))
        self.assertEqual(state["queue"], [])

    def test_history(self):
        row = dict(open=True, ids=["1"], merged=False, bot=False, rejected=False, created=self.now)
        history = dict(complete=True, known=[], records={"1": row})
        def reason():
            return eligible(self.policy, "1", self.now, history)
        self.assertEqual(reason(), "open")
        row.update(open=False, closed=self.now-30*DAY+1)
        self.assertEqual(reason(), "cooldown")
        row["closed"] -= 1
        self.assertEqual(reason(), "eligible")
        row["rejected"] = True
        self.assertEqual(reason(), "rejected")
        self.cfg["excluded"] = ["1"]
        row["rejected"] = False
        self.assertEqual(reason(), "excluded")
        self.cfg["excluded"] = []
        row["merged"] = True
        self.assertEqual(reason(), "merged or removed")

    def test_deferred_repository_yields_first_position_and_backs_off(self):
        stale = dict(id="1", name="old/tool", stars=500, topics=["cli"], first_seen=1)
        fresh = dict(id="2", name="new/tool", stars=500, first_seen=2)
        state = dict(queue=[stale, fresh])
        now = self.now
        for step in range(10):
            defer(stale, now, 0)
            self.assertEqual(stale["due"] - now, min(HOUR * (2 ** step), 7 * DAY))
            for fair in (False, True):
                self.assertEqual(rotate(self.cfg, state, lambda q: {}, set(), Counter(), now, fair=fair),
                                 [fresh])
                self.assertEqual(rotate(self.cfg, state, lambda q: {}, set(), Counter(), stale["due"], fair=fair),
                                 [fresh, stale])
            now = stale["due"]
        defer(stale, now, now + 8 * DAY)
        self.assertEqual(stale["due"], now + 8 * DAY)

    def test_due_retry_survives_continuous_new_search_results(self):
        for fair in (False, True):
            retry = dict(id="1", name="old/tool", stars=500)
            state = dict(queue=[retry])
            cfg = dict(self.cfg, max_search_pages_per_run=1)
            defer(retry, self.now, 0)
            for step in range(1, 5):
                now = self.now + step * DAY
                def search(q):
                    return {"search": [dict(name="tool/item", id=str(i + step * 100),
                                            stars=500, topics=["cli"], license="MIT")
                                       for i in range(100)]}
                batch = rotate(cfg, state, search, set(), Counter(), now, fair=fair)
                self.assertIn(retry, batch[:3])
                self.assertEqual(len({item["id"] for item in batch}), len(batch))
                defer(retry, now, 0)
                state["queue"] = [item for item in state["queue"]
                                  if item == retry or item not in batch[:3]]

    def test_separate_daily_limits_and_shared_open_limit(self):
        cfg = self.policy["submission"]
        records = {i: dict(bot=True, created=self.now, open=False, issue=i+1) for i in range(19)}
        history = dict(complete=True, records=records)
        records["other"] = dict(bot=False, created=self.now, open=True)
        self.assertEqual(remaining(cfg, history, self.now, issue=True), 1)
        self.assertEqual(remaining(cfg, history, self.now), 3)
        for i in range(3):
            records["auto"+str(i)] = dict(bot=True, created=self.now, open=False)
        self.assertEqual(remaining(cfg, history, self.now), 0)
        self.assertEqual(remaining(cfg, history, self.now, issue=True), 1)
        records[19] = dict(bot=True, created=self.now, open=False, issue=20)
        self.assertEqual(remaining(cfg, history, self.now, issue=True), 0)
        self.assertEqual(remaining(cfg, history, self.now+DAY, issue=True), 10)
        for i in range(10):
            records[i]["open"] = True
        for issue in (True, False):
            self.assertEqual(remaining(cfg, history, self.now+DAY, issue=issue), 0)

    def test_limits(self):
        cfg = self.policy["submission"]
        history = dict(complete=False, records={})
        slots = lambda: remaining(cfg, history, self.now)
        self.assertEqual(slots(), 0)
        history["complete"] = True
        for i in range(3):
            self.assertEqual(slots(), 3-i)
            history["records"][i] = dict(bot=True, created=self.now, open=False)
        self.assertEqual(slots(), 0)
        self.now += DAY
        self.assertEqual(slots(), 3)
        for i in range(10):
            history["records"][i] = dict(bot=True, created=self.now-DAY, open=True)
        self.assertEqual(slots(), 0)
        history["records"][0]["open"] = False
        self.assertEqual(slots(), 1)
