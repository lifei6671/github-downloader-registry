import json
import os
import re
import subprocess
import time
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import discover
import issue_submission as form
import submit
from discovery_state import COOLDOWN, ISSUE_WORKFLOW, REPORT, STATE, epoch
from policy import load, parse
from registry import HEAD, REPO, SOURCE
from test_discovery_state import BASE, BOT, NOW, RID, execution
from test_submit import plan, simulated_env

URL = "https://github.com/test/tool"
BODY = form.FIELD + "\r\n\r\n" + URL + "\r\n\r\n### 应用简介\r\n\r\n@other $(ignored)"
ISSUE = dict(number=47, title="[收录] Test", state="open", body=BODY, user=dict(type="User", id=2))


class SubmissionForm(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.work = self.tmp/"discovery"
        event = self.tmp/"event.json"
        event.write_text(json.dumps(dict(repository=dict(id=int(SOURCE)), issue=ISSUE, action="opened")))
        env = dict(simulated_env(), GITHUB_EVENT_NAME="issues", GITHUB_WORKFLOW_REF=REPO+"/"+ISSUE_WORKFLOW+"@"+HEAD,
                   ISSUE_SUBMISSIONS="true", GITHUB_EVENT_PATH=str(event), TEST_ID="", DISCOVERY_WRITE="false")
        self.enterContext(patch.dict(os.environ, env))
        self.policy = load()
        self.policy["submission"].update(dry_run=False, test_ids=[])
        self.policy["classification"]["mode"] = "active"
        self.policy["quality"]["mode"] = "report"
        for module in ("issue_submission", "submit"):
            self.enterContext(patch(module+".load", return_value=self.policy))
        self.enterContext(patch("discover.WORK", self.work))
        self.enterContext(patch("issue_submission.WORK", self.work))
        self.enterContext(patch("submit.WORK", self.work))
        self.enterContext(patch("submit.TICKET", self.tmp/"ticket"))
        for prefix in ("discover", "submit", "issue_submission"):
            self.enterContext(patch(prefix+".git", return_value=BASE))
        self.enterContext(patch("discover.remote", return_value=BASE))
        self.live = self.enterContext(patch("issue_submission.Budget.api", return_value=ISSUE))
        self.upstream = self.enterContext(patch("issue_submission.Budget.get", return_value=dict(
            id=int(RID), full_name="Test/Tool", stargazers_count=500)))
        self.enterContext(patch("issue_submission.acquire", return_value="tool"))
        self.enterContext(patch("issue_submission.snapshot", return_value=("commit", None,
                          dict(catalog_id="test", packages=[], categories=[]))))
        self.enterContext(patch("issue_submission.restore", return_value=dict(cooldown=0)))
        self.enterContext(patch("issue_submission.known", return_value=set()))
        self.history = dict(complete=True, known=[], records={})
        self.enterContext(patch("issue_submission.ledger", return_value=self.history))
        self.candidate = plan()
        self.candidate["sample"].update(repository=dict(id=RID, owner="test", name="tool"),
                                        topics=["terminal-emulator"], description="Terminal")
        self.inspect = self.enterContext(patch("issue_submission.cli", return_value=dict(self.candidate, status="manual")))
        self.propose = self.enterContext(patch("issue_submission.proposal", return_value=self.candidate))

    def test_issue_stars_require_live_confirmation(self):
        self.inspect.return_value["stars"] = 9000
        for change in (dict(stargazers_count=499), dict(stargazers_count=None), dict(stargazers_count="500"),
                       dict(id=456), dict(full_name="other/tool")):
            with self.subTest(change=change):
                self.upstream.return_value = dict(id=int(RID), full_name="test/tool", stargazers_count=500) | change
                self.assertEqual(form.review(self.tmp), "stars")
        self.upstream.side_effect = ValueError("incomplete GitHub response")
        self.assertEqual(form.review(self.tmp), "stars")
        self.assertEqual(self.upstream.call_args.args, ("repos/test/tool",))
        self.propose.assert_not_called()
        self.assertFalse((self.work/REPORT).exists())
    def test_form(self):
        self.assertEqual(form.repository(BODY), "test/tool")
        self.assertEqual(form.repository(form.FIELD+"\n\n"+URL+"/"), "test/tool")
        for value in ("http://github.com/test/tool", "https://github.com.evil/test/tool",
                      URL+"?x=y", URL+"/issues", URL+"\nother", URL+"\n"+form.FIELD,
                      "https://github.com/test/..", URL+";echo", URL+"/../repo", ""):
            self.assertIsNone(form.repository(form.FIELD+"\n\n"+value))
        self.assertIsNone(form.repository("### wrong\n"+URL))

    def test_category_must_match_a_single_catalog_entry(self):
        def field(value):
            return BODY + "\r\n\r\n### 建议分类\r\n\r\n" + value + "\r\n\r\n### GitHub 图标地址\r\n"
        for value in ("系统工具", "system", " SYSTEM "):
            self.assertEqual(form.suggested_category(field(value)), "system")
        for value in ("", "_No response_", "unknown", "系统工具\n其他", "[system](https://example.org)",
                      "系统工具\n### 建议分类\n系统工具"):
            self.assertIsNone(form.suggested_category(field(value)))

    def test_issue_category_fallback_and_attestation(self):
        issue = dict(ISSUE, body=BODY+"\n### 建议分类\n\n系统工具")
        self.live.return_value = issue
        sample = self.candidate["sample"]
        sample.update(topics=["system-monitor", "driver-updater"], description="Live hardware stats")
        self.assertIsNone(discover.decide(self.policy, sample)[0]["category"])
        package = dict(parse(self.candidate["package"]), category_id="system", description=sample["description"])
        self.propose.side_effect = discover.proposal
        with (patch("issue_submission.event_issue", return_value=issue),
              patch("discover.cli", return_value=dict(self.candidate, status="ready",
                    package=json.dumps(package))) as replay):
            self.assertEqual(form.review(self.tmp), "ready")
            request = replay.call_args.args[1]
            self.assertEqual(request["category_id"], "system")
            self.assertNotIn("tags", request)
            recorded = parse((self.work/REPORT).read_bytes())["plans"][0]
            self.assertEqual(recorded["category_source"], "issue")
            self.assertIn("申请人建议", submit.body(recorded))
            proof = submit.attestation(recorded)
            self.assertEqual(proof["issue_category"], "system")
            discover.verify_decision(self.policy, sample, package, proof["class_proof"], proof["issue_category"])
            for changed in (None, "cli"):
                with self.assertRaises(ValueError):
                    discover.verify_decision(self.policy, sample, package, proof["class_proof"], changed)
            with self.assertRaisesRegex(ValueError, "issue category changed"):
                form.verify_issue([dict(recorded, issue_category="cli")], submit.Budget())
            with self.assertRaises(ValueError):
                discover.verify_decision(self.policy, dict(sample, topics=["terminal-emulator"]),
                                         package, proof["class_proof"], "system")

    def test_automatic_category_wins_and_missing_category_stays_manual(self):
        issue = dict(ISSUE, body=BODY+"\n### 建议分类\n系统工具")
        self.live.return_value = issue
        with patch("issue_submission.event_issue", return_value=issue):
            self.assertEqual(form.review(self.tmp), "ready")
        row = self.propose.call_args.args[1]
        self.assertEqual(row["category"], "cli")
        self.assertNotIn("issue_category", row)
        self.candidate["sample"].update(topics=[], description="")
        self.live.return_value = dict(issue, body=BODY+"\n### 建议分类\nunknown")
        with patch("issue_submission.event_issue", return_value=self.live.return_value):
            self.assertEqual(form.review(self.tmp), "category")

    def test_exact_lgpl_licenses(self):
        for license_id in ("LGPL-3.0", "LGPL-2.1", "LGPL-2.0", "NOASSERTION"):
            with self.subTest(license=license_id):
                self.candidate["sample"]["license"] = license_id
                expected = "ready" if license_id in ("LGPL-3.0", "LGPL-2.1") else "license"
                self.assertEqual(form.review(self.tmp), expected)

    def test_unpublished_master_stops_before_inspection(self):
        source = parse(discover.SOURCE_FILE.read_bytes())
        with (patch("issue_submission.snapshot", discover.snapshot), patch("discover.fetch"),
              patch("discover.blob", return_value=json.dumps(dict(source, packages=[])).encode()),
              self.assertRaisesRegex(ValueError, "catalog is behind master")):
            form.review(self.tmp)
        self.inspect.assert_not_called()
        self.assertFalse((self.work/REPORT).exists())

    @patch("submit.request")
    def test_queue_rollover_and_result(self, request):
        issue = dict(ISSUE, comments=1, labels=[])
        bot = dict(id=form.ACTIONS_BOT_ID, type="Bot")
        with patch.dict(os.environ, RESULT="quota", GH_TOKEN="fake"):
            form.respond()
        message = request.call_args.args[1]["body"]
        self.assertIn(form.REPLIES["quota"], message)
        reply = dict(body=message, user=bot, created_at="2026-12-22T23:59:59Z")
        midnight = epoch("2026-12-23T00:00:00Z")
        comments = [reply]
        issues = [issue]
        def api(path):
            return issues if path.startswith("issues?") else comments
        self.assertFalse(form.next_retry(api, midnight-1))
        self.assertEqual(form.next_retry(api, midnight), form.issue_key(issue))
        with patch.dict(issue, body="edited"):
            self.assertFalse(form.next_retry(api, midnight))
        comments[:] = [dict(reply, user=ISSUE["user"])]
        self.assertFalse(form.next_retry(api, midnight))
        comments[:] = [dict(reply, body=form.LEGACY_QUOTA)]
        issues[:] = [dict(issue, **change) for change in (
            dict(locked=True), dict(labels=[dict(name="rejected")]), dict(state="closed"),
            dict(pull_request={}), dict(title="question"))]
        self.assertFalse(form.next_retry(api, midnight))
        issues.extend([dict(issue, number=58), dict(issue, number=59)])
        self.assertEqual(form.next_retry(api, midnight), form.issue_key(issues[-2]))
        comments.append(dict(reply, body=form.REPLIES["open"]))
        self.assertFalse(form.next_retry(api, midnight))

    @patch("submit.request")
    def test_retry_checks_live_issue_and_avoids_repeat_comments(self, request):
        with patch.dict(os.environ, GITHUB_EVENT_NAME="schedule", RETRY_ISSUE=form.issue_key(ISSUE)):
            for change in (dict(state="closed"), dict(locked=True), dict(labels=[dict(name="rejected")]),
                           dict(title="[收录] changed"), dict(body="edited")):
                self.live.return_value = dict(ISSUE, **change)
                with self.assertRaisesRegex(ValueError, "issue closed or changed"):
                    form.review(self.tmp)
            self.live.return_value = ISSUE
            self.upstream.return_value["stargazers_count"] = 499
            self.assertEqual(form.review(self.tmp), "stars")
            self.upstream.return_value["stargazers_count"] = 500
            self.history["records"] = {i: dict(ids=[], bot=True, open=False, created=int(time.time()), issue=i+1)
                                       for i in range(20)}
            self.assertEqual(form.review(self.tmp), "quota")
            for status in ("quota", "cooldown"):
                with patch.dict(os.environ, RESULT=status):
                    form.respond()
            request.assert_not_called()
            self.history["records"][0].update(ids=[RID], open=True)
            self.assertEqual(form.review(self.tmp), "open")
            self.propose.assert_not_called()

    def test_setup_matches_issue_trigger_and_cli(self):
        workflow = Path(ISSUE_WORKFLOW).read_text(encoding="utf-8")
        self.assertIn("  issues:\n    types: [opened, reopened]", workflow)
        self.assertIn("cron: '11,41 * * * *'", workflow)
        self.assertIn("automation/issue_submission.py queue", workflow)
        self.assertIn("steps.queue.outputs.retry != ''", workflow)
        self.assertEqual(workflow.count("if: steps.prepare.outputs.result != 'quota'"), 2)
        for path in ("automation/README.md", "automation/discovery.md"):
            guide = Path(path).read_text(encoding="utf-8")
            self.assertTrue(any("Policies" in line and "`issues`" in line for line in guide.splitlines()), path)
        guide = Path("README.md").read_text(encoding="utf-8")
        self.assertIn("registry add --help\nregistry validate .\nregistry add ", guide)
        self.assertIn("`icon_url`", guide)
        self.assertNotIn("registry discover .", guide)
        self.assertNotIn("旧版按", guide)

    def test_submission_queues_preserve_pending_jobs(self):
        workflows = Path(ISSUE_WORKFLOW).parent
        for name in ("publish", "issue-submission", "discover", "test-submission", "repair"):
            source = (workflows/(name+".yml")).read_text(encoding="utf-8")
            groups = re.findall(r"(?m)^([ ]*)group: (.*registry-(?:discovery|submissions).*)$", source)
            self.assertEqual(len(groups), 1 if name in ("publish", "repair") else 2, name)
            if name != "repair":
                if name == "issue-submission":
                    self.assertIn("'registry-discovery'", groups[0][1])
                else:
                    self.assertEqual(groups[0][1], "registry-discovery")
                self.assertIn("  group: " + groups[0][1], source.split("jobs:")[0])
            for indent, group in groups:
                block = source.split(indent+"group: "+group+"\n", 1)[1].splitlines()[:2]
                self.assertCountEqual(block, [indent+"queue: max", indent+"cancel-in-progress: false"], name)
        for name in ("discover", "test-submission", "issue-submission"):
            source = Path(".github/workflows", name+".yml").read_text(encoding="utf-8")
            sections = source.split("name: discovery-cooldown")
            self.assertEqual(len(sections), 3 if name == "issue-submission" else 2)
            for before, after in zip(sections, sections[1:]):
                self.assertIn("if: always() && !cancelled()", before.rsplit("- uses:", 1)[1])
                self.assertIn("/discovery/"+COOLDOWN, after.splitlines()[1])
            self.assertIn("submit.py submit", sections[-2])

    def test_cooldown_precedes_collection_and_survives_deferral(self):
        until = int(time.time())+900
        with patch("issue_submission.restore", return_value=dict(cooldown=until)):
            self.assertEqual(form.review(self.tmp), "cooldown")
        self.inspect.assert_not_called()
        self.assertFalse((self.work/COOLDOWN).exists())  # Do not republish inherited limits.

        def limited(tool, request, budget):
            budget.cooldown = until+1
            return dict(status="deferred")
        self.inspect.side_effect = limited
        self.assertEqual(form.review(self.tmp), "cooldown")
        state = parse((self.work/COOLDOWN).read_bytes())
        self.assertEqual(state["cooldown"], until+1)
        self.assertIn("timestamp", state)
        self.assertNotIn("history", state)
        self.assertFalse((self.work/REPORT).exists())

        def interrupted(tool, request, budget):
            budget.cooldown = until+2
            raise TimeoutError
        self.inspect.side_effect = interrupted
        with self.assertRaises(TimeoutError):
            form.review(self.tmp)
        self.assertEqual(parse((self.work/COOLDOWN).read_bytes())["cooldown"], until+2)

    def test_open_pr_precedes_closed_history_in_either_order(self):
        waiting = dict(ids=[RID], open=True)
        closed = dict(ids=[RID], open=False, merged=False, rejected=False, closed=int(time.time()))
        for past in (closed, dict(closed, rejected=True), dict(closed, merged=True)):
            for first, second in ((past, waiting), (waiting, past)):
                self.history["records"] = {"11": first, "12": second}
                self.assertEqual(form.review(self.tmp), "open")
        self.propose.assert_not_called()

    def test_open_pr_precedes_eligibility_feedback(self):
        self.history["records"]["1"] = dict(ids=[RID], open=True)
        for change in (dict(package=None), dict(status="deferred"),
                       dict(sample=dict(self.candidate["sample"], license="NOASSERTION")),
                       dict(sample=dict(self.candidate["sample"], topics=[], description=""))):
            self.inspect.return_value = dict(self.candidate, status="manual") | change
            self.assertEqual(form.review(self.tmp), "open")
        self.propose.assert_not_called()

    @patch("submit.subprocess.run")
    def test_write_rate_limit(self, run):
        budget = submit.Budget()
        run.return_value = subprocess.CompletedProcess([], 1, b"HTTP/2.0 429\r\nRetry-After: 900\r\n\r\n{}")
        with patch("time.time", return_value=NOW), self.assertRaises(ValueError):
            with discover.record_limit(self.work, dict(run=1), budget):
                submit.request("git/trees", {}, "fake", budget)
        self.assertIn("-i", run.call_args.args[0])
        self.assertEqual(parse((self.work/COOLDOWN).read_bytes())["cooldown"], NOW+900)

    @patch("submit.remote", return_value=BASE)
    @patch("submit.find_branch", return_value=None)
    @patch("submit.request")
    def test_withdrawal_before_branch(self, request, branch, remote):
        self.candidate["issue"] = ISSUE["number"]
        budget = Mock()
        budget.get.return_value = self.upstream.return_value
        for early in (True, False):
            request.reset_mock()
            request.return_value = dict(sha=BASE)
            reads = [dict(ISSUE, state="closed")] if early else [ISSUE, dict(ISSUE, body="edited")]
            budget.api.side_effect = lambda path: reads.pop(0) if path.startswith("issues/") else dict(tree=dict(sha=BASE))
            with self.assertRaisesRegex(ValueError, "issue closed or changed"):
                submit.send(self.candidate, BASE, BASE, budget, self.history, "fake")
            self.assertEqual([call.args[0] for call in request.call_args_list],
                             [] if early else ["git/trees", "git/commits"])

    @patch("submit.remote", return_value=BASE)
    @patch("submit.find_branch", return_value=BASE)
    @patch("submit.request")
    def test_issue_pr_ready_for_review(self, request, branch, remote):
        self.candidate["issue"] = ISSUE["number"]
        budget = Mock()
        budget.get.return_value = self.upstream.return_value
        self.history["records"] = {i: dict(ids=[], bot=True, created=int(time.time()), open=False, branch="other")
                                   for i in range(3)}
        budget.api.side_effect = lambda path: ISSUE if path == "issues/47" else []
        request.return_value = dict(number=52, user=dict(id=BOT), head=dict(sha=BASE), draft=False)
        with patch("submit.ledger", return_value=self.history):
            self.assertEqual(submit.send(self.candidate, BASE, BASE, budget, self.history, "fake"), 52)
        request.assert_called_once()
        endpoint, payload = request.call_args.args[:2]
        self.assertEqual(endpoint, "pulls")
        self.assertIs(payload["draft"], False)
        self.assertIn("Closes #47", payload["body"].splitlines())

    def test_scope_and_evidence(self):
        discover.guard()
        submit.scope(self.policy, RID)
        for change in (dict(dry_run=True), dict(test_ids=[RID])):
            restricted = dict(self.policy, submission=dict(self.policy["submission"], **change))
            with patch("issue_submission.load", return_value=restricted), self.assertRaisesRegex(ValueError, "disabled"):
                form.review(self.tmp)
        self.inspect.assert_not_called()
        for bad in (dict(ISSUE_SUBMISSIONS="false"), dict(BOT_ID=""), dict(GITHUB_WORKFLOW_REF="other")):
            with patch.dict(os.environ, bad), self.assertRaises(ValueError):
                submit.scope(self.policy, RID)
        for bad in (dict(GITHUB_SHA="wrong"), dict(GITHUB_WORKFLOW_REF="wrong"),
                    dict(GITHUB_RUN_ATTEMPT="2"), dict(GITHUB_REF="refs/heads/other")):
            with patch.dict(os.environ, bad), self.assertRaises(ValueError):
                discover.guard()
        self.candidate["issue"] = 47
        evidence = parse(submit.stamp(self.candidate)[len(submit.STAMP):])
        self.assertEqual(evidence["issue"], 47)
        run = dict(execution(123), event="issues", path=ISSUE_WORKFLOW)
        with patch("submit.time.time", return_value=NOW):
            submit.trusted_run(lambda _: run, evidence, BASE)
            scheduled = dict(run, event="schedule")
            submit.trusted_run(lambda _: scheduled, evidence, BASE)
            with self.assertRaises(ValueError):
                submit.trusted_run(lambda _: scheduled, dict(run=123), BASE)
            for bad in (dict(path="other"), dict(event="schedule", path=discover.WORKFLOW),
                        dict(event="workflow_dispatch", actor=dict(id=submit.OWNER))):
                with self.assertRaises(ValueError):
                    submit.trusted_run(lambda _: dict(run, **bad), evidence, BASE)
            with self.assertRaises(ValueError):
                submit.trusted_run(lambda _: run, dict(run=123), BASE)

    def test_active_quality_requires_trial_build(self):
        from test_quality import fixture
        self.policy["quality"]["mode"] = "active"
        plan = fixture()
        self.upstream.return_value["id"] = int(plan["id"])
        expected = plan.pop("aggregate")
        sample = plan["sample"]
        sample.update(topics=["terminal-emulator"], description="Terminal")
        releases = [dict(release_id=r["release_id"], assets=[dict(asset_id=a["asset_id"], download_count=5000)
                    for a in r["assets"]]) for r in sample["releases"]]
        plan.update(name="test/tool", observation=dict(repository_id=plan["id"], observed_at=sample["observed_at"],
                    created_at="2024-01-01T00:00:00Z", releases=releases))
        self.inspect.return_value = self.propose.return_value = plan
        previous = self.tmp/"previous.json"
        with (patch("issue_submission.snapshot", return_value=("commit", previous, dict(catalog_id="test", packages=[], categories=[]))),
              patch("issue_submission.recheck", return_value=expected) as trial,
              patch("time.time", return_value=epoch(sample["observed_at"]))):
            self.assertEqual(form.review(self.tmp), "ready")
        self.assertEqual(trial.call_args.args[2], previous)
        recorded = parse((self.work/REPORT).read_bytes())["plans"][0]
        self.assertEqual(recorded["aggregate"], expected)
        self.assertEqual(recorded["quality"]["grade"], "priority")

    def test_prepare_budget_and_limit(self):
        self.assertEqual(form.review(self.tmp), "ready")
        report = parse((self.work/REPORT).read_bytes())
        until = int(time.time()) + 900
        def limited(tool, plan, previous, budget):
            budget.cooldown = until
            raise ValueError("rate limited")
        with (patch("submit.snapshot", return_value=("commit", None, dict(catalog_id="test"))),
              patch("submit.acquire"), patch("submit.known"), patch("submit.ledger", return_value=self.history),
              patch("submit.remote", side_effect=lambda ref: BASE if ref == HEAD else "commit"),
              patch("submit.find_branch", return_value=None), patch("submit.recheck") as trial):
            for left in (15, 16, 17, 18):
                (self.work/REPORT).write_text(json.dumps(dict(report, remaining=left)))
                with self.assertRaisesRegex(ValueError, "insufficient submission budget"):
                    submit.prepare(self.tmp)
                self.assertFalse(submit.TICKET.exists())
            (self.work/REPORT).write_text(json.dumps(dict(report, remaining=19)))
            trial.side_effect = submit.CandidateDeferred("upstream read incomplete")
            with self.assertRaisesRegex(submit.CandidateDeferred, "upstream read incomplete"):
                submit.prepare(self.tmp)
            self.assertFalse(submit.TICKET.exists())
            trial.side_effect = limited
            with self.assertRaisesRegex(ValueError, "rate limited"):
                submit.prepare(self.tmp)
            self.assertEqual(parse((self.work/COOLDOWN).read_bytes())["cooldown"], until)
            self.assertFalse(submit.TICKET.exists())
            trial.side_effect = None
            submit.prepare(self.tmp)
            ticket = parse(submit.TICKET.read_bytes())
            self.assertEqual(ticket["remaining"], 19)
            with patch("submit.binding", return_value=report["identity"]), patch("submit.send") as send:
                for left in (15, 16, 17, 18):
                    submit.TICKET.write_text(json.dumps(dict(ticket, remaining=left)))
                    with self.assertRaisesRegex(ValueError, "insufficient submission budget"):
                        submit.submit()
                def busy(api, known, history, bot, now):
                    api.__self__.charge(3)
                    return self.history
                submit.TICKET.write_text(json.dumps(ticket))
                with patch("submit.Budget.api", new=lambda self, path: ISSUE), patch("submit.ledger", side_effect=busy):
                    with self.assertRaisesRegex(ValueError, "insufficient submission budget"):
                        submit.submit()
                send.assert_not_called()

    def test_queued_review_and_prepare(self):
        # Unattended discoveries have already spent their entire daily budget.
        self.history["records"] = {i: dict(ids=[], bot=True, created=int(time.time()), open=False)
                                   for i in range(3)}
        with patch.dict(os.environ, GITHUB_EVENT_NAME="schedule", RETRY_ISSUE=form.issue_key(ISSUE)):
            self.review_and_prepare()

    def test_review_and_prepare(self):
        self.review_and_prepare()

    def review_and_prepare(self):
        self.assertEqual(form.review(self.tmp), "ready")
        self.assertEqual(self.inspect.call_args.args[1]["repositories"], ["test/tool"])
        report = parse((self.work/REPORT).read_bytes())
        self.assertNotIn("$(ignored)", str(report))
        body = submit.body(report["plans"][0]).splitlines()
        self.assertIn("来自收录申请 #47", body)
        self.assertEqual([line for line in body if line.startswith("Closes ")], ["Closes #47"])
        (self.tmp/"previous.json").write_text('{"catalog_id":"test"}')
        with (patch("submit.snapshot", return_value=("commit", self.tmp/"previous.json", dict(catalog_id="test"))),
              patch("submit.acquire", return_value="tool"), patch("submit.known", return_value=set()),
              patch("submit.remote", side_effect=[BASE, "commit"]), patch("submit.ledger", return_value=self.history),
              patch("submit.find_branch", return_value=None), patch("submit.recheck") as checked):
            submit.prepare(self.tmp)
            checked.assert_called_once()
        output = self.tmp/"output"
        with (patch("submit.send", return_value=52) as send, patch("submit.ledger", return_value=self.history),
              patch("submit.binding", return_value=report["identity"]),
              patch.dict(os.environ, APP_TOKEN="fake", GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(self.tmp/"summary"))):
            self.live.return_value = dict(ISSUE, state="closed")
            with self.assertRaises(ValueError):
                submit.submit()
            send.assert_not_called()
            self.live.return_value = ISSUE
            send.return_value = None
            submit.submit()
            self.assertEqual(output.read_text().strip(), "result=stars")
            output.write_text("")
            send.reset_mock()
            send.return_value = 52
            submit.submit()
            send.assert_called_once()
            self.assertEqual(output.read_text().strip(), "pr=52")

    @patch("submit.remote", return_value=BASE)
    @patch("submit.ledger")
    @patch("submit.find_branch")
    @patch("submit.request")
    def test_star_drop_prevents_branch_or_pr(self, request, branch, ledger, remote):
        self.candidate.update(issue=ISSUE["number"])
        request.return_value = dict(sha=BASE)
        ledger.return_value = self.history
        budget = Mock()
        budget.api.side_effect = lambda path: ISSUE if path.startswith("issues/") else (
            [] if path.startswith("pulls?") else dict(tree=dict(sha=BASE)))
        for existing, counts in ((None, [499]), (None, [500, 499]), (BASE, [499])):
            with self.subTest(existing=existing, counts=counts):
                request.reset_mock()
                branch.side_effect = [existing, BASE]
                budget.get.side_effect = [dict(id=int(RID), full_name="test/tool", stargazers_count=n) for n in counts]
                self.assertIsNone(submit.send(self.candidate, BASE, BASE, budget, self.history, "fake"))
                writes = [c.args[0] for c in request.call_args_list]
                self.assertNotIn("pulls", writes)
                self.assertEqual("git/refs" in writes, len(counts) > 1)

    def test_invalidated_request(self):
        self.candidate["issue"] = 47
        budget = Mock()
        for bad in (dict(body="changed"), dict(state="closed"), dict(user=dict(id=3)), dict(pull_request={})):
            budget.api.return_value = dict(ISSUE, **bad)
            with self.assertRaises(ValueError):
                form.verify_issue([self.candidate], budget)
        budget.api.return_value = ISSUE
        for bad in ([], [self.candidate]*2, [dict(self.candidate, issue=48)], [dict(self.candidate, name="other/tool")]):
            with self.assertRaises(ValueError):
                form.verify_issue(bad, budget)

    def test_review_stops(self):
        for status, expected in (("existing", "existing"), ("deferred", "failed"), ("invalid", "failed")):
            self.inspect.return_value = dict(status=status)
            self.assertEqual(form.review(self.tmp), expected)
        for update, expected in ((dict(license="NOASSERTION"), "license"), (dict(fork=True), "license"),
                                 (dict(description="", topics=[]), "category")):
            self.inspect.return_value = dict(self.candidate, status="manual", sample=dict(self.candidate["sample"], **update))
            self.assertEqual(form.review(self.tmp), expected)
        self.inspect.return_value = dict(self.candidate, status="manual")
        self.history["records"]["1"] = dict(ids=[RID], open=True)
        self.assertEqual(form.review(self.tmp), "open")
        self.history["records"].clear()
        with patch("issue_submission.remaining", return_value=0):
            self.assertEqual(form.review(self.tmp), "quota")
        self.propose.assert_not_called()
        self.assertFalse(self.work.exists())

    @patch("submit.request")
    def test_response_is_fixed(self, request):
        for result, pr, expected in (("ready", "52", "已创建收录 PR #52，请等待维护者审核。"), ("ready", "bad", form.REPLIES["failed"]),
                                     ("existing", "", form.REPLIES["existing"]), ("@untrusted", "", form.REPLIES["failed"])):
            with patch.dict(os.environ, GH_TOKEN="fake", RESULT=result, PR_NUMBER=pr):
                form.respond()
                self.assertEqual(request.call_args.args[0], "issues/47/comments")
                self.assertIn(expected, request.call_args.args[1]["body"])
