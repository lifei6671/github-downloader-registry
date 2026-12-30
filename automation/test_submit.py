import base64
import hashlib
import os
import unittest
import tempfile
from pathlib import Path
import discover
from policy import parse
from unittest.mock import patch, Mock

import submit
from discover import collect, guard, proposal, recheck
from discovery_state import Budget, MAX_AGE, PREFIX
from model import encode
from policy import load
from registry import HEAD as MASTER, REPO, SOURCE
from test_discovery_state import BASE, HEAD, BOT, RID, NOW, execution, OWNER
from test_registry import state_zip


def legacy_policy():
    policy = load()
    policy["quality"]["mode"] = policy["classification"]["mode"] = "off"
    return policy


def plan():
    package = encode(dict(id="github:"+RID, repository=dict(id=RID, owner="test", name="tool"),
                          description="@user ![x](https://example.org)", category_id="cli"))
    sample = dict(license="MIT", topics=["cli"], description=parse(package)["description"])
    return dict(id=RID, class_proof=discover.decide(legacy_policy(), sample)[1], definition=hashlib.sha256(package.encode()).hexdigest(),
                evidence="d"*64, origin="upstream", path="packages/test/tool.json",
                sample=sample, name="test/tool",
                category_source="topic", package=package, reviews=[
                    dict(id="arm64", tag="v1", group="", target=None, hits=None)])


def upstream(stars=500):
    return dict(id=int(RID), full_name="Test/Tool", stargazers_count=stars)


def run():
    r = execution(123)
    r.update(actor={"id":OWNER}, path=".github/workflows/test-submission.yml", event="workflow_dispatch")
    return r


def simulated_env():
    return dict(GITHUB_REPOSITORY=REPO, GITHUB_REPOSITORY_ID=SOURCE,
                GITHUB_REF=MASTER, GITHUB_RUN_ID="123", GITHUB_SHA=BASE,
                GITHUB_RUN_ATTEMPT="1", GITHUB_ACTOR_ID="3665700", TEST_ID=RID,
                GITHUB_EVENT_NAME="workflow_dispatch", BOT_ID=str(BOT), DISCOVERY_WRITE="true",
                GITHUB_WORKFLOW_REF=REPO+"/"+run()["path"]+"@"+MASTER)


@patch.dict(os.environ, simulated_env())
class Approval(unittest.TestCase):
    def setUp(self):
        self.policy = legacy_policy()
        for target in ("discover.load", "submit.load"):
            stub = patch(target, side_effect=legacy_policy)
            stub.start()
            self.addCleanup(stub.stop)
        self.policy["submission"].update(dry_run=False, test_ids=[RID])

    @patch("discover.git", return_value=BASE)
    @patch("discover.remote", return_value=BASE)
    def test_scope(self, remote, git):
        guard()
        submit.scope(self.policy, RID)
        for key in ("GITHUB_REF", "GITHUB_REPOSITORY_ID", "GITHUB_REPOSITORY", "GITHUB_RUN_ATTEMPT",
                    "GITHUB_EVENT_NAME", "GITHUB_SHA", "GITHUB_WORKFLOW_REF"):
            with patch.dict(os.environ, {key:"other"}), self.assertRaises(ValueError):
                guard()
        for key in ("GITHUB_WORKFLOW_REF", "TEST_ID", "GITHUB_ACTOR_ID", "DISCOVERY_WRITE", "BOT_ID"):
            with patch.dict(os.environ, {key:""}), self.assertRaises(ValueError):
                submit.scope(self.policy, RID)
        self.policy["submission"]["dry_run"] = True
        with self.assertRaises(ValueError):
            submit.scope(self.policy, RID)

    @patch("submit.time.time", return_value=NOW)
    def test_attestation(self, clock):
        submit.trusted_run(lambda _: run(), dict(run=123), BASE)
        for k in ("head_branch", "path", "event", "head_sha", "run_attempt"):
            with self.assertRaises(ValueError):
                submit.trusted_run(lambda _: dict(run(), **{k:"bad"}), dict(run=123), BASE)
        clock.return_value += MAX_AGE+1
        with self.assertRaises(ValueError):
            submit.trusted_run(lambda _: run(), dict(run=123), BASE)

    def test_bot_updated_twice_rechecks_original_plan_with_current_tool(self):
        p = plan()
        pr = dict(number=7, user=dict(type="Bot", id=BOT),
                  head=dict(repo={"id":int(SOURCE)}, ref=PREFIX+RID))
        parents = {"update2": "update1 current", "update1": HEAD+" intermediate", HEAD: BASE}
        files = {HEAD: "original", "update2": "original"}

        def git(operation, *args):
            if operation == "diff":
                return p["path"]
            if operation == "ls-tree":
                return files[args[0]]
            if operation == "merge-base":
                return args[0]
            if "--format=%P" in args:
                return parents[args[-1]]
            self.assertEqual(args[-1], HEAD)
            return submit.stamp(p)

        with (tempfile.TemporaryDirectory() as root, patch("submit.git", side_effect=git),
              patch("submit.fetch") as fetch, patch("submit.blob", return_value=b"old lock") as blob,
              patch("submit.verify_report", return_value=p) as report, patch("discover.cli") as cli,
              patch("submit.Budget.get", return_value=upstream())):
            tree = Path(root)
            dest = tree/p["path"]
            dest.parent.mkdir(parents=True)
            dest.write_bytes(p["package"].encode())
            cli.return_value = dict(p, status="ready")

            def validate():
                submit.validate_bot(pr, "github:"+RID, "current", "update2", tree, "new tool", BOT)

            validate()
            fetch.assert_called_once_with("refs/pull/7/head", "update2", depth=submit.SYNC_DEPTH)
            self.assertEqual(blob.call_args.args[0], BASE)
            self.assertEqual(report.call_args.args[2:], (BASE, hashlib.sha256(b"old lock").hexdigest()))
            self.assertEqual(cli.call_args.args[0], "new tool")
            cli.return_value = dict(p, status="ready", evidence="changed")
            with self.assertRaises(ValueError):
                validate()
            files["update2"] = "modified"
            with self.assertRaisesRegex(ValueError, "differs from original"):
                validate()
            parents["update2"] = "update1 unrelated"
            with self.assertRaisesRegex(ValueError, "current master"):
                validate()

    @patch("submit.time.time", return_value=NOW)
    def test_bot_check_freshness(self, clock):
        p = plan()
        pr = dict(user=dict(type="Bot", id=BOT),
                  head=dict(repo={"id":int(SOURCE)}, ref=PREFIX+RID))
        def git(operation, *args):
            if operation == "diff":
                return p["path"]
            if "--format=%P" in args:
                return BASE
            return submit.stamp(p)
        ident = dict(repo=SOURCE, run=123, attempt=1, base=BASE,
                     policy=submit.digest(submit.POLICY), tool=submit.digest(submit.LOCK))
        report = dict(identity=ident, plans=[p], counts={})
        def api(path, raw=False):
            if raw:
                return state_zip(report, submit.REPORT)
            if "artifacts?" in path:
                return dict(artifacts=[dict(name="discovery-report", expired=False, id=1,
                                             workflow_run={"id":123}, size_in_bytes=1024)])
            return run()
        with (tempfile.TemporaryDirectory() as root, patch("submit.git", side_effect=git),
              patch("submit.Budget.api", side_effect=api), patch("discover.cli") as cli,
              patch("submit.Budget.get", return_value=upstream()) as live):
            tree = Path(root)
            dest = tree/p["path"]
            dest.parent.mkdir(parents=True)
            dest.write_bytes(p["package"].encode())
            def check(base=BASE):
                submit.validate_bot(pr, "github:"+RID, base, HEAD, tree, "tool", BOT)
            cli.return_value = dict(p, status="ready")
            check()
            for stars in (499, None, "500"):
                live.return_value = upstream(stars)
                with self.subTest(stars=stars), self.assertRaisesRegex(ValueError, "Star"):
                    check()
            live.return_value = upstream()
            with self.assertRaises(ValueError):
                check(HEAD)
            for status, evidence in (("deferred", p["evidence"]), ("ready", "changed")):
                cli.return_value = dict(p, status=status, evidence=evidence)
                with self.assertRaises(ValueError):
                    check()
            cli.return_value = dict(p, status="ready")
            for key in ("definition", "id", "origin", "evidence", "class_proof"):
                report["plans"] = [dict(p, **{key:"other"})]
                with self.assertRaises(ValueError):
                    check()
            report["plans"] = [p]
            ident["run"] += 1
            with self.assertRaises(ValueError):
                check()
            ident["run"] -= 1
            clock.return_value += MAX_AGE+1
            with self.assertRaises(ValueError):
                check()
            clock.return_value = NOW
            check()
            pr["user"]["type"] = "User"
            with self.assertRaises(ValueError):
                check()

    def test_scheduled_prepare_isolates_only_known_candidate_failures(self):
        original = plan()
        other = dict(original, id="987654321", name="test/second")
        catalog = dict(catalog_id="test", packages=[])
        history = dict(complete=True, known=[], records={})
        scenarios = ("read", "changed", "all", "cooldown", "definition", "branch", "incomplete", "baseline")
        for case in scenarios:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as root:
                folder = Path(root)
                ticket = folder/"ticket"
                env = dict(GITHUB_EVENT_NAME="schedule", TEST_ID="", GITHUB_STEP_SUMMARY=str(folder/"summary"),
                           GITHUB_WORKFLOW_REF=REPO+"/"+discover.WORKFLOW+"@"+MASTER)
                identity = discover.binding(BASE, catalog)
                counts = dict(incomplete=int(case == "incomplete"))
                discover.save(folder/submit.REPORT, dict(identity=identity, catalog_sha="catalog", counts=counts,
                              plans=[original, other], remaining=150, deadline=Budget().deadline))
                discover.save(folder/submit.STATE, dict(identity, catalog_sha="catalog", history=history, cooldown=0))

                def trial(tool, entry, previous, budget):
                    if entry["id"] != RID and case != "all":
                        return
                    if case == "cooldown":
                        budget.cooldown = budget.deadline
                    if case in ("read", "all", "cooldown"):
                        discover.verify_evidence(dict(status="deferred"), entry)
                    if case in ("changed", "definition"):
                        field = "evidence" if case == "changed" else "definition"
                        discover.verify_evidence(dict(entry, status="ready", **{field: "different"}), entry)

                def remote(ref):
                    return BASE if ref == MASTER else ("moved" if case == "baseline" else "catalog")

                with (patch.dict(os.environ, env), patch("submit.WORK", folder), patch("submit.TICKET", ticket),
                      patch("discover.remote", side_effect=remote), patch("submit.remote", side_effect=remote),
                      patch("discover.git", return_value=BASE), patch("submit.git", return_value=BASE),
                      patch("submit.snapshot", return_value=("catalog", None, catalog)), patch("submit.acquire"),
                      patch("submit.ledger", return_value=history), patch("submit.recheck", side_effect=trial),
                      patch("submit.find_branch", return_value=None) as branch):
                    if case == "branch":
                        branch.side_effect = ValueError("branch differs")
                    if case in ("read", "changed"):
                        submit.prepare(folder)
                        self.assertEqual(parse(ticket.read_bytes())["plans"], [other])
                        self.assertEqual(branch.call_count, 1)
                        notice = (folder/"summary").read_text()
                        self.assertIn(original["name"], notice)
                        self.assertIn("read incomplete" if case == "read" else "release evidence changed", notice)
                    else:
                        with self.assertRaises(ValueError):
                            submit.prepare(folder)
                        self.assertFalse(ticket.exists())

    def test_star_drop_skips_only_that_scheduled_submission(self):
        first = plan()
        second = dict(first, id="456", name="test/second")
        history = dict(complete=True, known=[], records={})
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            ticket = folder/"ticket"
            summary = folder/"summary"
            env = dict(GITHUB_EVENT_NAME="schedule", GITHUB_STEP_SUMMARY=str(summary), APP_TOKEN="fake",
                       GITHUB_WORKFLOW_REF=REPO+"/"+discover.WORKFLOW+"@"+MASTER, TEST_ID="")
            discover.save(ticket, dict(identity={}, catalog_sha=BASE, remaining=100, deadline=Budget().deadline,
                                       history=history, plans=[first, second]))
            with (patch.dict(os.environ, env), patch("submit.TICKET", ticket), patch("submit.guard"),
                  patch("submit.git", return_value=BASE), patch("submit.binding", return_value={}),
                  patch("submit.ledger", return_value=history), patch("submit.send", side_effect=[None, (52, HEAD)])):
                submit.submit()
            report = summary.read_text()
            self.assertIn("Deferred Repository test/tool", report)
            self.assertIn("500 Star", report)
            self.assertIn("repository 456 PR 52", report)

    def test_daily_submission_scope(self):
        policy = load()
        policy["submission"].update(dry_run=False, test_ids=[])
        workflow = REPO + "/.github/workflows/discover.yml@" + MASTER
        with patch.dict(os.environ, GITHUB_WORKFLOW_REF=workflow, GITHUB_EVENT_NAME="schedule", TEST_ID=""):
            submit.scope(policy, RID)
            for change in (dict(GITHUB_EVENT_NAME="workflow_dispatch"), dict(DISCOVERY_WRITE="false"),
                           dict(TEST_ID=RID), dict(BOT_ID="")):
                with self.subTest(change=change), patch.dict(os.environ, change), self.assertRaises(ValueError):
                    submit.scope(policy, RID)
            for change in (dict(dry_run=True), dict(test_ids=[RID])):
                with patch.dict(policy["submission"], change), self.assertRaises(ValueError):
                    submit.scope(policy, RID)

    def test_discovery_does_not_close_issues(self):
        self.assertNotIn("Closes #", submit.body(plan()))

    def test_escape(self):
        text = submit.body(plan())
        self.assertIn("未入选", text)
        self.assertNotIn("@user", text)
        self.assertNotIn("https://example.org", text)

    def test_published_definitions_match_before_trial(self):
        first, second = dict(id="a", name="a"), dict(id="b", name="b")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            owner = root/"owner"
            owner.mkdir()
            discover.save(owner/"a.json", dict(first, icon_url="https://example.org/icon.png"))
            discover.save(owner/"b.json", second)
            source = dict(categories=["cli"])
            catalog = dict(source, packages=[second, first], revision=1)
            discover.check_published(source, catalog, root)
            for packages in ([first], [first, second, dict(id="c")], [first, dict(second, name="old")]):
                with self.subTest(packages=packages), self.assertRaisesRegex(ValueError, "catalog is behind"):
                    discover.check_published(source, dict(catalog, packages=packages), root)
            with self.assertRaisesRegex(ValueError, "catalog is behind"):
                discover.check_published(source, dict(catalog, categories=[]), root)

    def test_trial_still_requires_one_candidate_and_no_removals(self):
        candidate = plan()
        package = parse(candidate["package"])["id"]
        with (patch("discover.cli", return_value=dict(candidate, status="ready")),
              patch("discover.run_cli") as trial, patch("discover.git", return_value=BASE),
              patch("discover.copy_source", side_effect=lambda tree: (tree/"packages").mkdir(parents=True))):
            for definitions, removed in (([package, "extra"], []), (["wrong"], []), ([package], ["old"]), ([], [])):
                trial.return_value = (dict(bytes=123), dict(definitions=definitions, removed=removed))
                with self.subTest(definitions=definitions, removed=removed), self.assertRaisesRegex(ValueError, "only the candidate"):
                    recheck(None, candidate, None, Budget())
            trial.return_value = (dict(bytes=123), dict(definitions=[package], removed=[]))
            self.assertEqual(recheck(None, candidate, None, Budget()), dict(bytes=123))

    @patch("discover.cli")
    def test_reject_before_write(self, cli):
        p = plan()
        cli.return_value = dict(p, status="ready", evidence="changed")
        for change in (dict(path="../tool.json"), dict(definition="invalid"), dict(package="{}"),
                       dict(path="automation/tool-version.json"), dict(id="1"), {}):
            with self.assertRaises((ValueError, KeyError)):
                recheck(None, dict(p, **change), None, Budget())
        self.assertEqual(cli.call_count, 1)
        self.assertEqual(cli.call_args.args[1]["mode"], "verify")

    @patch("discover.cli")
    def test_queue(self, cli):
        row = dict(name="test/tool", id=RID, license="MIT", stars=500)
        cli.side_effect = lambda _, req, budget: (dict(search=[row]) if req["mode"] == "search"
                                                  else dict(plan(), status="manual"))
        state = dict(history=dict(known=[], records={}, complete=True))
        selected, counts = collect(None, self.policy, Budget(), state, NOW, [])
        self.assertEqual(selected[0]["category"], "cli")
        self.assertEqual(state["queue"], [row])
        discover.evaluated(state, [RID], NOW)
        self.assertEqual(state["queue"], [])
        self.assertEqual(collect(None, self.policy, Budget(), state, NOW+1, [])[0], [])
        state["history"]["records"]["1"] = dict(bot=False, ids=[RID], open=True)
        self.assertEqual(collect(None, self.policy, Budget(), state, NOW+1, [row])[0], [])
        self.assertEqual(state["decisions"][0]["reason"], "open")

    @patch("discover.cli")
    def test_targeted_discovery_requires_stars_before_inspection(self, cli):
        state = dict(history=dict(known=[], records={}, complete=True))
        targeted = [dict(name="test/tool", id=RID, stars=499)]
        rows, counts = collect(None, self.policy, Budget(), state, NOW, targeted)
        self.assertEqual((rows, counts["stars"]), ([], 1))
        cli.assert_not_called()

    @patch("discover.cli")
    def test_manual_dry_run(self, cli):
        policy = self.policy
        policy["submission"].update(dry_run=True, test_ids=[RID])
        sample = dict(plan(), status="manual")
        for scenario in ("upstream", "model", "empty", "partial"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as root:
                directory = Path(root)
                old = directory/"catalog.json"
                old.write_bytes(b"{}")
                catalog = dict(catalog_id="catalog", revision=2, packages=[], categories=[dict(id="cli")])
                env = dict(GITHUB_RUN_NUMBER="1", GITHUB_WORKFLOW_REF=REPO+"/.github/workflows/discover.yml@"+MASTER,
                           GITHUB_OUTPUT=str(directory/"output"), GITHUB_STEP_SUMMARY=str(directory/"summary"))
                history = dict(complete=True, known=[RID] if scenario=="empty" else [], records={})
                policy["ai"]["enabled"] = scenario=="model"
                if scenario == "model":
                    discover.save(directory/"suggestions.json", dict(calls=1, suggestions={
                        RID:dict(description="终端工具", category_id="cli")}))
                def reply(tool, req, budget):
                    if req["mode"] == "search":
                        return dict(search=[])
                    if req["mode"] == "inspect":
                        return sample
                    if scenario == "model":
                        self.assertNotIn("description", req)
                    return dict(plan(), status="ready")
                cli.side_effect = reply
                with (patch.dict(os.environ, env), patch("discover.WORK", directory),
                      patch("discover.TEMP", directory), patch("discover.git", return_value=BASE),
                      patch("discover.remote", return_value=BASE), patch("discover.command"),
                      patch("discover.acquire"), patch("discover.snapshot", return_value=("catalog", old, catalog)),
                      patch("discover.restore", return_value={}), patch("discover.ledger", return_value=history),
                      patch("discover.Budget.get", return_value=dict(upstream(), private=False)),
                      patch("discover.recheck", return_value={"bytes": 400}) as review):
                    if scenario == "partial":
                        review.side_effect = ValueError("incomplete")
                    discover.scan(directory, policy)
                    discover.finalize(directory, policy)
                report = parse((directory/discover.REPORT).read_bytes())
                self.assertEqual((directory/"output").read_text().strip(), "ready=false")
                self.assertEqual(report["counts"]["verified"], int(scenario in ("upstream", "model")))
                self.assertEqual(report["counts"]["submitted"], 0)
                self.assertEqual(report["counts"].get("incomplete", 0), int(scenario == "partial"))
                self.assertEqual(report["model"].get("calls", 0), int(scenario=="model"))
                if report["plans"]:
                    self.assertEqual(report["plans"][0]["origin"], "upstream")

    @patch("discover.cli")
    def test_model_conflict(self, cli):
        p = dict(plan(), category="cli", conflict=False)
        answer = dict(category_id="network", description="终端工具")
        categories = [dict(id="network")]
        self.assertIsNone(proposal(None, p, answer, categories, self.policy, Budget()))
        cli.assert_not_called()

    @patch("submit.remote", return_value="")
    def test_absent_branch(self, lookup):
        api = Mock(side_effect=AssertionError("unexpected REST polling"))
        self.assertIsNone(submit.find_branch(api, BASE, PREFIX+RID, plan()))
        lookup.assert_called_once_with("refs/heads/"+PREFIX+RID)
        with self.assertRaises(ValueError):
            submit.find_branch(api, BASE, "master", plan())
        api.assert_not_called()

    @patch("submit.remote", return_value=HEAD)
    @patch("submit.time.time", return_value=NOW)
    def test_orphan(self, clock, lookup):
        p = plan()
        def api(path, raw=False):
            if raw:
                identity = dict(repo=SOURCE, run=123, attempt=1, base=BASE,
                                policy=submit.digest(submit.POLICY), tool=submit.digest(submit.LOCK))
                return state_zip(dict(identity=identity, plans=[p], counts={}), submit.REPORT)
            if "artifacts?" in path:
                return dict(artifacts=[dict(name="discovery-report", expired=False, id=1,
                                             workflow_run={"id":123}, size_in_bytes=1024)])
            if path.startswith("actions/"):
                return run()
            if "blobs" in path:
                return dict(content=base64.b64encode(p["package"].encode()))
            return dict(author=dict(id=BOT), parents=[dict(sha=BASE)],
                        files=[dict(sha=HEAD, filename=p["path"], status="added")],
                        commit=dict(message=submit.stamp(p)))
        self.assertEqual(submit.find_branch(api, BASE, PREFIX+RID, p), HEAD)
        for changed in (dict(path="other"), dict(evidence="changed"), dict(package="changed")):
            with self.assertRaises(ValueError):
                submit.find_branch(api, BASE, PREFIX+RID, dict(p, **changed))

    @patch.dict(os.environ, GITHUB_EVENT_NAME="schedule")
    @patch("submit.remote", return_value=BASE)
    @patch("submit.ledger", return_value=dict(complete=True, records={}, known=[], bot_id=BOT))
    @patch("submit.find_branch")
    @patch("submit.request")
    def test_scheduled_star_gate_before_write_and_pr(self, request, branch, ledger, remote):
        budget = Mock()
        budget.api.side_effect = lambda path: [] if path.startswith("pulls?") else dict(tree=dict(sha=BASE))
        request.return_value = dict(sha=HEAD, user=dict(id=BOT), head=dict(sha=HEAD), number=52)
        for existing, replies in ((None, [upstream(499)]), (None, [upstream(), upstream(499)]),
                                  (HEAD, [upstream(None)]), (HEAD, [ValueError("API unavailable")]),
                                  (HEAD, [dict(upstream(), id=1)])):
            with self.subTest(existing=existing, replies=replies):
                branch.side_effect = [existing, HEAD]
                budget.get.side_effect = replies
                request.reset_mock()
                self.assertIsNone(submit.send(plan(), BASE, BASE, budget, dict(records={}, known=[]), "test"))
                writes = [call.args[0] for call in request.call_args_list]
                self.assertEqual(writes, ["git/trees", "git/commits", "git/refs"] if len(replies) == 2 else [])

    @patch("submit.remote", return_value=BASE)
    @patch("submit.find_branch", return_value=HEAD)
    def test_scheduled_pr_ready_but_manual_test_stays_draft(self, branch, remote):
        budget = Mock()
        budget.get.return_value = upstream()
        budget.api.return_value = []
        history = dict(complete=True, records={}, known=[], bot_id=BOT)
        for event, draft in (("schedule", False), ("workflow_dispatch", True)):
            with self.subTest(event=event), patch.dict(os.environ, GITHUB_EVENT_NAME=event), patch("submit.request") as request:
                request.return_value = dict(number=52, user=dict(id=BOT), head=dict(sha=HEAD), draft=draft)
                submit.send(plan(), BASE, BASE, budget, history, "test")
                request.assert_called_once()
                self.assertEqual(request.call_args.args[0], "pulls")
                self.assertIs(request.call_args.args[1]["draft"], draft)

    @patch("submit.remote", return_value=BASE)
    @patch("submit.find_branch", return_value=HEAD)
    @patch("submit.request")
    def test_reconcile(self, request, branch, remote):
        budget = Mock()
        budget.get.return_value = upstream()
        budget.api.return_value = []
        history = dict(complete=True, records={}, known=[], bot_id=BOT)
        def send():
            submit.send(plan(), BASE, BASE, budget, history, "test")
        request.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            send()
        self.assertEqual(request.call_count, 1)
        self.assertEqual(request.call_args.args[0], "pulls")
        history["records"]["123"] = dict(branch=PREFIX+RID, head=HEAD)
        with self.assertRaises(ValueError):
            send()
        self.assertEqual(request.call_count, 1)
        history["records"].clear()
        budget.api.side_effect = lambda path: [{}] if "state=open" in path else []
        with self.assertRaises(ValueError):
            send()
        self.assertEqual(request.call_count, 1)

    @patch("submit.remote", return_value=BASE)
    @patch("submit.find_branch", return_value=None)
    @patch("submit.request")
    def test_disconnect(self, request, branch, remote):
        budget = Mock()
        budget.get.return_value = upstream()
        budget.api.return_value = {"tree": {"sha": BASE}}
        request.side_effect = [dict(sha=BASE), dict(sha=HEAD), TimeoutError]
        with self.assertRaises(TimeoutError):
            submit.send(plan(), BASE, BASE, budget, {}, "test")
        self.assertEqual([c.args[0] for c in request.call_args_list],
                         ["git/trees", "git/commits", "git/refs"])
        tree = request.call_args_list[0].args[1]["tree"]
        self.assertEqual([(f["mode"], f["path"]) for f in tree], [("100644", plan()["path"])])
