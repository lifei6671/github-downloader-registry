import base64
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path
import tempfile
import unittest
from unittest.mock import ANY, Mock, patch

import discover
import issue_submission as form
import submit
from discovery_state import COOLDOWN, ISSUE_WORKFLOW, REPORT, STATE, epoch
from policy import load, parse
from registry import HEAD, REPO, SOURCE
from test_discovery_state import BASE, BOT, HEAD as PR_HEAD, NOW, RID, execution, proposal as bot_pr
from test_registry import state_zip
from test_submit import plan, simulated_env

URL = "https://github.com/test/tool"
BODY = form.FIELD + "\r\n\r\n" + URL + "\r\n\r\n### 应用简介\r\n\r\n@other $(ignored)"
ISSUE = dict(number=47, title="[收录] Test", state="open", body=BODY, user=dict(type="User", id=2))
ICON = "https://raw.githubusercontent.com/test/tool/main/art/icon.svg"
SUGGESTED = dict(category="development", description="本地编辑器 & 文件工具", icon=ICON)
FULL = (form.FIELD + "\r\n\r\n" + URL + "\r\n\r\n### 建议分类\r\n\r\n开发工具\r\n\r\n"
        "### 应用简介\r\n\r\n本地编辑器   & 文件工具\r\n\r\n### GitHub 图标地址\r\n\r\n"
        + URL + "/blob/main/art/icon.svg")


class SubmissionTemplate(unittest.TestCase):
    def test_form_examples_are_accepted_together(self):
        import yaml

        template = form.ROOT/".github/ISSUE_TEMPLATE/submit-app.yml"
        fields = yaml.safe_load(template.read_text(encoding="utf-8"))["body"]
        intro = fields[0]["attributes"]["value"]
        self.assertIn(f"{form.load()['discovery']['star_reference']} Star", intro)
        body = []
        for field in fields[1:]:
            attributes = field["attributes"]
            self.assertTrue(attributes["description"])
            value = "文件传输与同步" if field["id"] == "category" else attributes["placeholder"]
            body.append(f"### {attributes['label']}\n\n{value}")
        body = "\n\n".join(body)
        name = form.repository(body)
        self.assertTrue(name)
        hints = form.suggestions(body, name)
        self.assertEqual(hints["category"], "transfer")
        self.assertTrue(hints["description"])
        self.assertTrue(hints["icon"])

    def test_optional_category_matches_catalog(self):
        import yaml

        template = form.ROOT/".github/ISSUE_TEMPLATE/submit-app.yml"
        fields = yaml.safe_load(template.read_text(encoding="utf-8"))["body"]
        category, = [field for field in fields if field.get("id") == "category"]
        self.assertEqual(category["type"], "dropdown")
        self.assertIs(category.get("validations", {}).get("required", False), False)
        attributes = category["attributes"]
        self.assertIs(attributes.get("multiple", False), False)
        self.assertNotIn("default", attributes)

        categories = parse(discover.SOURCE_FILE.read_bytes())["categories"]
        self.assertEqual(attributes["options"], [item["name"] for item in categories])
        guide = (form.ROOT/"README.md").read_text(encoding="utf-8").split("## 分类示例\n", 1)[1].split("\n## ", 1)[0]
        examples = re.findall(r"^\| ([^|]+) \| [^|]+ \| [^|]+ \|$", guide, re.MULTILINE)
        self.assertEqual(examples[2:], attributes["options"])
        for item in categories:
            with self.subTest(category=item["id"]):
                body = f"{form.FIELD}\n\n{URL}\n\n### {attributes['label']}\n\n{item['name']}"
                self.assertEqual(form.suggestions(body, "test/tool"), {"category": item["id"]})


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

    def merge_fixture(self):
        self.candidate.update(issue=ISSUE["number"], suggestions=dict(description=None))
        identity = discover.binding(BASE, parse(discover.SOURCE_FILE.read_bytes()))
        submit.TICKET.write_text(json.dumps(dict(identity=identity, catalog_sha=BASE, plans=[self.candidate])))
        output = self.tmp/"merge-output"
        self.enterContext(patch.dict(os.environ, PR_NUMBER="52", PR_HEAD=PR_HEAD,
                                     GITHUB_OUTPUT=str(output), APP_TOKEN="fake"))
        self.enterContext(patch("submit.remote", return_value=BASE))
        self.enterContext(patch("submit.time.sleep"))
        self.upstream.return_value.update(archived=False, fork=False, private=False, license=dict(spdx_id="MIT"))
        branch = submit.PREFIX+RID
        self.pr = dict(state="open", draft=False, locked=False, labels=[], body=submit.body(self.candidate),
                       user=dict(id=BOT, type="Bot"), head=dict(repo=dict(id=int(SOURCE)), ref=branch, sha=PR_HEAD),
                       base=dict(ref="master", sha=BASE))
        self.status = dict(context="registry/validated", state="success", creator=dict(id=form.ACTIONS_BOT_ID),
                           target_url=f"https://github.com/{REPO}/actions/runs/1234")
        self.run_info = dict(head_branch=branch, head_sha=PR_HEAD, head_repository=dict(id=int(SOURCE)),
                             path=".github/workflows/validate.yml", event="pull_request_target",
                             status="completed", conclusion="success")
        self.responses = {f"commits/{PR_HEAD}/statuses": [self.status], "actions/runs/1234": self.run_info,
                          "pulls/52": self.pr, "issues/47": ISSUE}
        self.live.side_effect = self.responses.__getitem__
        self.merge = self.enterContext(patch("submit.request", return_value=dict(merged=True, sha="c"*40)))
        return output

    def test_merge_only_validated_issue_head(self):
        output = self.merge_fixture()
        submit.merge_issue()
        self.merge.assert_called_once_with("pulls/52/merge", dict(sha=PR_HEAD, merge_method="merge"),
                                           "fake", ANY, method="PUT")
        self.assertEqual(output.read_text().strip(), "result=merged")

    def test_mitnc_merge_requires_same_file_as_reviewed_sample(self):
        raw = b"reviewed license bytes"
        sample = self.candidate["sample"]
        sample.update(license=form.MITNC, license_sha256=hashlib.sha256(raw).hexdigest())
        self.policy["discovery"]["licenses"].append(form.MITNC)
        output = self.merge_fixture()
        repo = dict(self.upstream.return_value, license=dict(spdx_id="NOASSERTION"))
        file = dict(encoding="base64", content=base64.encodebytes(raw).decode())
        reads = {"repos/test/tool": repo, "repos/test/tool/license": file}
        self.upstream.side_effect = reads.__getitem__
        for change in (dict(encoding="none"), dict(content="!"), dict(content=""),
                       dict(content=base64.b64encode(raw+b" amended").decode())):
            with self.subTest(change=change), patch.dict(file, change):
                submit.merge_issue()
        with patch.dict(repo, license=dict(spdx_id="MIT")):
            submit.merge_issue()
        self.merge.assert_not_called()
        self.assertFalse(output.exists())
        submit.merge_issue()
        self.merge.assert_called_once()
        self.assertEqual(output.read_text().strip(), "result=merged")

    def test_mitnc_identifier_and_unknown_license_cannot_authorize_merge(self):
        budget = Mock()
        repo = dict(self.upstream.return_value, archived=False, fork=False, private=False)
        for label in ("NOASSERTION", form.MITNC):
            budget.get.return_value = dict(repo, license=dict(spdx_id=label))
            for observed in ("MIT", form.MITNC, "NOASSERTION"):
                self.candidate["sample"]["license"] = observed
                self.assertFalse(form.confirmed_for_merge(budget, "test/tool", self.candidate, self.policy["discovery"]))
        self.assertTrue(all(call.args == ("repos/test/tool",) for call in budget.get.call_args_list))

    def test_merge_waits_and_stops_on_timeout_or_untrusted_status(self):
        self.merge_fixture()
        read = Mock(side_effect=[[], [dict(self.status, state="pending")], [self.status], self.run_info])
        self.assertTrue(submit.validated(read, PR_HEAD, submit.PREFIX+RID))
        for change in (dict(state="failure"), dict(state="pending"), dict(creator=dict(id=BOT)),
                       dict(target_url="https://example.org"), dict(context="other")):
            with self.subTest(change=change), patch.dict(self.status, change):
                submit.merge_issue()
        for change in (dict(path=".github/workflows/maintenance.yml"), dict(head_sha=BASE),
                       dict(head_repository=dict(id=2)), dict(conclusion="cancelled")):
            with self.subTest(change=change), patch.dict(self.run_info, change):
                submit.merge_issue()
        self.merge.assert_not_called()

    def test_merge_rechecks_issue_pr_repository_and_baseline(self):
        self.merge_fixture()
        for update in (dict(stargazers_count=499), dict(license=None), dict(fork=True),
                       dict(archived=True), dict(private=True), dict(id=999)):
            with self.subTest(update=update), patch.dict(self.upstream.return_value, update):
                submit.merge_issue()
        for update in (dict(locked=True), dict(labels=[dict(name="rejected")]), dict(state="closed"),
                       dict(body=FULL)):
            with self.subTest(update=update), patch.dict(self.responses, {"issues/47": dict(ISSUE, **update)}):
                with self.assertRaises(ValueError):
                    submit.merge_issue()
        for update in (dict(state="closed"), dict(draft=True), dict(user=dict(id=2)), dict(body="changed"),
                       dict(head=dict(self.pr["head"], sha=BASE)), dict(head=dict(self.pr["head"], repo=dict(id=1))),
                       dict(base=dict(ref="master", sha=PR_HEAD)), dict(labels=[dict(name="rejected")])):
            with self.subTest(update=update), patch.dict(self.pr, update), self.assertRaises(ValueError):
                submit.merge_issue()
        with patch("submit.remote", side_effect=[BASE, PR_HEAD]), self.assertRaises(ValueError):
            submit.merge_issue()
        with patch.dict(os.environ, **simulated_env()), self.assertRaises(ValueError):
            submit.merge_issue()
        self.merge.assert_not_called()

    def test_scheduled_issue_merge_refusal_does_not_report_success(self):
        output = self.merge_fixture()
        self.merge.return_value = dict(merged=False)
        with patch.dict(os.environ, GITHUB_EVENT_NAME="schedule", RETRY_ISSUE=form.issue_key(ISSUE)):
            with self.assertRaisesRegex(ValueError, "automatic merge refused"):
                submit.merge_issue()
        self.merge.assert_called_once()
        self.assertFalse(output.exists())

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
        self.assertEqual(form.repository(form.FIELD+"\n\nHTTPS://GitHub.com/Test/Tool/"), "Test/Tool")
        for value in ("http://github.com/test/tool", "https://github.com.evil/test/tool",
                      "HTTPS://GitHub.com.evil/Test/Tool/", "HTTPS://GitHub.com@evil.example/Test/Tool/",
                      URL+"?x=y", URL+"/issues", URL+"\nother", URL+"\n"+form.FIELD,
                      "https://github.com/test/..", URL+";echo", URL+"/../repo", ""):
            self.assertIsNone(form.repository(form.FIELD+"\n\n"+value))
        self.assertIsNone(form.repository("### wrong\n"+URL))

    def test_category_must_match_a_single_catalog_entry(self):
        def field(value):
            return BODY + "\r\n\r\n### 建议分类\r\n\r\n" + value + "\r\n\r\n### GitHub 图标地址\r\n"
        for value in ("系统工具", "system", " SYSTEM "):
            self.assertEqual(form.suggestions(field(value), "test/tool").get("category"), "system")
        for value in ("", "_No response_", "unknown", "系统工具\n其他", "[system](https://example.org)",
                      "系统工具\n### 建议分类\n系统工具"):
            self.assertIsNone(form.suggestions(field(value), "test/tool").get("category"))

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
            discover.verify_decision(self.policy, sample, package, proof["class_proof"], recorded["suggestions"])
            for changed in (None, dict(recorded["suggestions"], category="cli")):
                with self.assertRaises(ValueError):
                    discover.verify_decision(self.policy, sample, package, proof["class_proof"], changed)
            with self.assertRaisesRegex(ValueError, "issue category changed"):
                form.verify_issue([dict(recorded, issue_category="cli")], submit.Budget())
            with self.assertRaises(ValueError):
                discover.verify_decision(self.policy, dict(sample, topics=["terminal-emulator"]),
                                         package, proof["class_proof"], recorded["suggestions"])

    def test_automatic_category_wins_and_missing_category_stays_manual(self):
        issue = dict(ISSUE, body=BODY+"\n### 建议分类\n系统工具")
        self.live.return_value = issue
        with patch("issue_submission.event_issue", return_value=issue):
            self.assertEqual(form.review(self.tmp), "ready")
        row = self.propose.call_args.args[1]
        self.assertEqual(row["category"], "cli")
        self.assertNotIn("issue_category", parse((self.work/REPORT).read_bytes())["plans"][0])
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

    def test_suggestion_fields(self):
        self.assertEqual(form.suggestions(FULL, "test/tool"), SUGGESTED)
        self.assertEqual(form.suggestions(FULL.replace("开发工具", "DEVELOPMENT"), "test/tool"), SUGGESTED)
        self.assertEqual(form.suggestions(BODY, "test/tool"), dict(description=None))
        self.assertEqual(form.suggestions("repo\n### 建议分类\n_No response_\n### 应用简介\n \n### GitHub 图标地址\n", "test/tool"), {})
        duplicate = FULL + "\n### 应用简介\nanother\n### 建议分类\ncli\n### GitHub 图标地址\n" + ICON
        self.assertEqual(form.suggestions(duplicate, "test/tool"), dict(category=None, description=None, icon=None))
        for text in ("x\ny", "a"*121, "<img src=x>", "![x](https://other)", "@admin", "a\u202eb"):
            hints = form.suggestions("repo\n### 建议分类\nunknown\n### 应用简介\n"+text, "test/tool")
            self.assertEqual(hints, dict(category=None, description=None))
        for text in ("图"*120, "C++ & Go", "支持 Node.js 和 my_file_name",
                     "基于 ASP.NET Core 的工具", "适用于 1~3 个项目"):
            self.assertEqual(form.suggestions("repo\n### 应用简介\n"+text, "test/tool"), dict(description=text))
        self.assertEqual(form.icon_url("test/tool", URL+"/raw/main/art/icon.svg"), ICON)
        self.assertEqual(form.icon_url("test/tool", ICON), ICON)
        for address in ("https://third.party/logo.png", URL+"/main/icon.png", URL+"/blob/../logo.png",
                        ICON.replace("test/tool", "test/other"), ICON.replace("https:", "http:"),
                        ICON.replace("/art/", "/%2e%2e/"), ICON.replace("/art/", "//"),
                        ICON.replace(".com/", ".com.evil/"), ICON.replace(".com/", ".com@evil/"),
                        ICON+"?token=private", ICON+"#x", ICON+".html", ICON+"x"*1024+".png"):
            self.assertIsNone(form.icon_url("test/tool", address), address)

    def test_issue_suggestions_generate_and_revalidate(self):
        issue = dict(ISSUE, body=FULL)
        self.live.return_value = issue
        sample = self.candidate["sample"]
        sample.update(description="Small utility", topics=[])
        rid = sample["repository"]["id"]
        package = dict(id="github:"+rid, repository=sample["repository"], category_id="development",
                       description=SUGGESTED["description"])
        raw = json.dumps(package)
        def replay(tool, req, budget):
            self.assertEqual(req["category_id"], "development")
            self.assertEqual(req["description"], SUGGESTED["description"])
            if req["mode"] == "verify":
                if req["candidate"] != package:
                    return dict(status="rejected")
            else:
                self.assertEqual(req["mode"], "replay")
                self.assertEqual(req["samples"], [sample])
            return dict(self.candidate, package=raw, status="ready", definition=hashlib.sha256(raw.encode()).hexdigest())
        with (patch("issue_submission.event_issue", return_value=issue),
              patch("issue_submission.proposal", discover.proposal), patch("discover.cli", side_effect=replay)):
            self.assertEqual(form.review(self.tmp), "ready")
            p = parse((self.work/REPORT).read_bytes())["plans"][0]
            actual = parse(p["package"])
            self.assertEqual(p["suggestions"], SUGGESTED)
            self.assertEqual(p["category_source"], "issue")
            self.assertEqual(p["origin"], "issue")
            self.assertEqual(actual, dict(package, icon_url=ICON))
            self.assertEqual(p["definition"], hashlib.sha256(p["package"].encode()).hexdigest())
            self.assertNotIn(SUGGESTED["description"], submit.stamp(p))
            self.assertNotIn(ICON, submit.stamp(p))
            for text in ("已采用申请人建议的分类", "采用申请简介", "采用项目图标", "Small utility"):
                self.assertIn(text, submit.body(p))
            def verify(candidate, data):
                discover.verify_candidate("tool", candidate, data, p["name"], discover.Budget(), self.policy)
            verify(p, actual)
            self.check_bot_validation(p)
            with (patch("discover.cli", return_value=dict(status="deferred")),
                  self.assertRaisesRegex(discover.CandidateDeferred, "upstream read incomplete")):
                verify(p, actual)
            with self.assertRaisesRegex(discover.CandidateDeferred, "release evidence changed"):
                verify(dict(p, evidence="outdated"), actual)
            with self.assertRaisesRegex(ValueError, "changed issue suggestions"):
                form.verify_issue([dict(p, suggestions={})], discover.Budget())
            with self.assertRaisesRegex(ValueError, "unexpected issue"):
                verify({k: v for k, v in p.items() if k != "issue"}, actual)
            with self.assertRaisesRegex(ValueError, "unapproved icon"):
                verify(p, dict(actual, icon_url=ICON+".png"))
            with self.assertRaisesRegex(ValueError, "package definition changed"):
                verify(dict(p, definition="forged"), actual)
            with self.assertRaisesRegex(ValueError, "classification"):
                verify(dict(p, class_proof="forged"), actual)
            with self.assertRaisesRegex(ValueError, "classification"):
                verify(dict(p, suggestions=dict(SUGGESTED, category="cli")), actual)
            with self.assertRaisesRegex(ValueError, "candidate no longer ready"):
                verify(p, dict(actual, description="edited"))
            sample["topics"] = ["terminal-emulator"]
            with self.assertRaisesRegex(ValueError, "classification"):
                verify(p, actual)

    def check_bot_validation(self, p):
        report = parse((self.work/REPORT).read_bytes())
        run_id = report["identity"]["run"]
        def read(path, raw=False):
            if raw:
                return state_zip(report, REPORT)
            if "artifacts?" in path:
                return dict(artifacts=[dict(name="discovery-report", expired=False, id=1,
                                            workflow_run={"id": run_id}, size_in_bytes=4096)])
            return dict(execution(run_id), event="issues", path=ISSUE_WORKFLOW)
        def git(operation, *args):
            if operation == "diff":
                return p["path"]
            return BASE if "--format=%P" in args else submit.stamp(p)
        target = self.tmp/p["path"]
        target.parent.mkdir(parents=True)
        target.write_bytes(p["package"].encode())
        pr = bot_pr()
        def validate():
            submit.validate_bot(pr, "github:"+RID, BASE, pr["head"]["sha"], self.tmp, "tool", BOT)
        with (patch("submit.time.time", return_value=NOW), patch("submit.git", side_effect=git),
              patch("submit.Budget.api", side_effect=read)):
            validate()
            target.write_bytes(p["package"].replace(ICON, ICON+".png").encode())
            with self.assertRaisesRegex(ValueError, "new definition"):
                validate()
            target.write_bytes(p["package"].encode())
            report["plans"][0]["suggestions"]["icon"] = ICON+".png"
            with self.assertRaisesRegex(ValueError, "unapproved icon"):
                validate()

    def test_invalid_fields_do_not_displace_upstream_or_automatic_icon(self):
        hints = form.suggestions(BODY+"\n### GitHub 图标地址\nhttps://outside.example/x.svg", "test/tool")
        sample = self.candidate["sample"]
        choice, proof = discover.decide(self.policy, sample, hints)
        row = dict(id=RID, sample=sample, category=choice["category"], conflict=False, class_proof=proof)
        package = dict(category_id=choice["category"], tags=choice["tags"], description=sample["description"])
        result = dict(self.candidate, package=json.dumps(package), status="ready")
        with patch("discover.cli", return_value=result) as cli:
            p = discover.proposal("tool", row, None, [], self.policy, None, hints=hints)
        self.assertNotIn("description", cli.call_args.args[1])
        self.assertEqual(parse(p["package"]), package)
        self.assertEqual(p["origin"], "upstream")
        text = submit.body(dict(p, suggestions=hints, issue=47))
        self.assertIn("保留上游简介", text)
        self.assertIn("自动采集", text)
        self.assertNotIn("outside.example", text)
        self.assertNotIn("$(ignored)", text)

    def test_plain_text_rejects_links_and_markup_before_replay(self):
        sample = self.candidate["sample"]
        for text in ("www.example.com/landing", "见 WWW.example.com", "example.com/docs", "参考 example.org", "**批量下载**",
                     "官网 example.ai", "详情见 docs.example.co.uk", "请访问 example.xyz?ref=tool",
                     "example.cloud:8080", "Node.js/docs", "~~~go", "~旧版~", "---", "***", "___", "- - -",
                     "~~已停用~~", "*强调*", "_强调_", "__强调__", "图"*121, "### GitHub 仓库地址"):
            with self.subTest(text=text):
                hints = form.suggestions("repo\n### 应用简介\n"+text, "test/tool")
                self.assertIsNone(hints.get("description"))
                choice, proof = discover.decide(self.policy, sample, hints)
                row = dict(id=RID, sample=sample, category=choice["category"], conflict=False, class_proof=proof)
                package = dict(category_id=choice["category"], tags=choice["tags"], description=sample["description"])
                with patch("discover.cli", return_value=dict(self.candidate, package=json.dumps(package), status="ready")) as cli:
                    p = discover.proposal("tool", row, None, [], self.policy, None, hints=hints)
                self.assertNotIn("description", cli.call_args.args[1])
                self.assertEqual(parse(p["package"])["description"], sample["description"])
                self.assertEqual(p["origin"], "upstream")

    def test_issue_does_not_resolve_competing_purposes(self):
        for name, text in (("video-player-video-downloader", "video player video downloader"),
                           ("video-player", "video downloader"), ("code-editor", "terminal emulator")):
            with self.subTest(name=name):
                sample = dict(repository=dict(name=name), description=text, topics=[])
                auto, _ = discover.decide(self.policy, sample)
                self.assertIsNone(auto["category"])
                self.assertEqual(auto["margin"], 0)
                for category in ("games", auto["first"]):
                    choice, proof = discover.decide(self.policy, sample, dict(category=category))
                    self.assertIsNone(choice["category"])
                    self.assertEqual(choice["reason"], "conflict")
                    with self.assertRaises(ValueError):
                        discover.verify_decision(self.policy, sample, dict(category_id=category, description=text),
                                                 proof, dict(category=category))

    def test_suggestions_do_not_reclassify_upstream_or_override_conflicts(self):
        sample = self.candidate["sample"]
        decision, _ = discover.decide(self.policy, sample, SUGGESTED)
        self.assertEqual(decision["category"], "cli")
        self.assertNotEqual(decision["rule"], "issue")
        p = dict(self.candidate, suggestions=SUGGESTED, category_source=decision["rule"])
        self.assertIn("与自动分类不同", submit.body(p))
        self.assertIn("建议分类与自动分类一致", submit.body(dict(p, suggestions=dict(category="cli"))))
        sample.update(topics=["terminal-emulator", "code-editor"])
        decision, _ = discover.decide(self.policy, sample, SUGGESTED)
        self.assertEqual(decision["reason"], "conflict")
        self.assertIsNone(decision["category"])
        sample.update(topics=[], description="")
        self.assertIsNone(discover.decide(self.policy, sample)[0]["category"])
        self.assertIsNone(discover.decide(self.policy, sample, dict(description="terminal emulator"))[0]["category"])

    def test_only_a_changed_remote_can_queue_a_trusted_checkout(self):
        with patch("discover.remote", return_value="new-master"):
            for operation in (lambda: form.review(self.tmp), lambda: submit.prepare(self.tmp), submit.submit):
                with self.assertRaises(discover.BaselineChanged):
                    operation()
            with patch.dict(os.environ, GITHUB_RUN_ATTEMPT="2"), self.assertRaisesRegex(
                    ValueError, "not current trusted master"):
                discover.guard()
        with patch("discover.remote", return_value=""), self.assertRaisesRegex(ValueError, "missing baseline"):
            discover.guard()
        self.inspect.assert_not_called()
        self.assertFalse(submit.TICKET.exists())

    @patch("submit.request")
    def test_baseline_retry_same_day_until_limit(self, request):
        issue = dict(ISSUE, comments=0, labels=[])
        comments = []
        def api(path):
            if path.startswith("issues?"):
                return [issue]
            return comments if "/comments?" in path else issue
        self.live.side_effect = api
        with patch.dict(os.environ, RESULT="baseline", GH_TOKEN="fake"):
            for attempt in range(1, form.MAX_BASELINE_RETRIES + 2):
                form.respond()
                self.assertEqual(request.call_count, attempt)
                body = request.call_args.args[1]["body"]
                comments.append(dict(body=body, user=dict(id=form.ACTIONS_BOT_ID, type="Bot")))
                issue["comments"] += 1
                if attempt <= form.MAX_BASELINE_RETRIES:
                    self.assertEqual(form.next_retry(api, int(time.time())), form.issue_key(issue))
                    with patch.dict(issue, body="modified"):
                        self.assertFalse(form.next_retry(api, int(time.time())))
                    os.environ.update(GITHUB_EVENT_NAME="schedule", RETRY_ISSUE=form.issue_key(issue))
                else:
                    self.assertFalse(form.next_retry(api, int(time.time())))

    @patch("submit.request")
    def test_baseline_retry_can_return_to_quota_queue(self, request):
        with patch.dict(os.environ, RESULT="quota", GH_TOKEN="fake", GITHUB_EVENT_NAME="schedule",
                        RETRY_ISSUE=form.issue_key(ISSUE)), patch(
                "issue_submission.latest_reply", return_value=dict(body=form.baseline_message(ISSUE, 1))):
            form.respond()
            self.assertEqual(request.call_args.args[1]["body"], form.quota_message(ISSUE))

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
        with patch("issue_submission.queued", return_value=True), patch.dict(
                os.environ, GITHUB_EVENT_NAME="schedule", RETRY_ISSUE=form.issue_key(ISSUE)):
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
                                       for i in range(self.policy["submission"]["max_issue_prs_per_utc_day"])}
            self.assertEqual(form.review(self.tmp), "quota")
            for status in ("quota", "cooldown"):
                with patch.dict(os.environ, RESULT=status), patch(
                        "issue_submission.latest_reply", return_value=dict(body=form.quota_message(ISSUE))):
                    form.respond()
            request.assert_not_called()
            self.history["records"][0].update(ids=[RID], open=True)
            self.history["records"][0]["bot"] = False
            self.assertEqual(form.review(self.tmp), "open")
            self.propose.assert_not_called()

    def test_setup_matches_issue_trigger_and_cli(self):
        workflow = Path(ISSUE_WORKFLOW).read_text(encoding="utf-8")
        self.assertIn("  issues:\n    types: [opened, reopened]", workflow)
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
        self.candidate["suggestions"] = dict(description=None)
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
        self.candidate.update(issue=ISSUE["number"], suggestions=dict(description=None))
        budget = Mock()
        budget.get.return_value = self.upstream.return_value
        budget.api.side_effect = lambda path: ISSUE if path == "issues/47" else []
        request.return_value = dict(number=52, user=dict(id=BOT), head=dict(sha=BASE), draft=False)
        with patch("submit.ledger", return_value=self.history):
            self.assertEqual(submit.send(self.candidate, BASE, BASE, budget, self.history, "fake"), (52, BASE))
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

    def test_retry_without_capacity_never_inspects_or_replies(self):
        count = self.policy["submission"]["max_issue_prs_per_utc_day"]
        self.history["records"] = {i: dict(ids=[], bot=True, created=int(time.time()), open=False, issue=i+1)
                                   for i in range(count)}
        with patch("issue_submission.queued", return_value=True), patch.dict(
                os.environ, GITHUB_EVENT_NAME="schedule", RETRY_ISSUE=form.issue_key(ISSUE)):
            self.assertEqual(form.review(self.tmp), "quota")
            self.inspect.assert_not_called()
            self.history["records"].clear()
            with patch("issue_submission.queued", return_value=False):
                self.assertEqual(form.review(self.tmp), "")
                self.inspect.assert_not_called()

    def test_quota_exhausted_after_review(self):
        self.assertEqual(form.review(self.tmp), "ready")
        count = self.policy["submission"]["max_issue_prs_per_utc_day"]
        self.history["records"] = {i: dict(ids=[], bot=True, created=int(time.time()), open=False, issue=i+1)
                                   for i in range(count)}
        with (patch("submit.snapshot", return_value=("commit", self.tmp/"previous.json", dict(catalog_id="test"))),
              patch("submit.acquire", return_value="tool"), patch("submit.known", return_value=set()),
              patch("submit.ledger", return_value=self.history), patch("submit.recheck") as checked,
              self.assertRaises(submit.QuotaFull)):
            submit.prepare(self.tmp)
        checked.assert_not_called()
        self.assertFalse(submit.TICKET.exists())
        with patch.dict(os.environ, RESULT="quota", GH_TOKEN="fake"), patch("submit.request") as request:
            form.respond()
            self.assertEqual(request.call_args.args[1], dict(body=form.quota_message(ISSUE)))

    def test_issue_submission_when_discovery_quota_is_full(self):
        count = self.policy["submission"]["max_new_prs_per_utc_day"]
        self.history["records"] = {i: dict(ids=[], bot=True, created=int(time.time()), open=False)
                                   for i in range(count)}
        self.review_and_prepare()

    def test_queued_review_and_prepare(self):
        with patch("issue_submission.queued", return_value=True), patch.dict(
                os.environ, GITHUB_EVENT_NAME="schedule", RETRY_ISSUE=form.issue_key(ISSUE)):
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
        with (patch("submit.send") as send, patch("submit.ledger", return_value=self.history),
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
            send.return_value = (52, PR_HEAD)
            submit.submit()
            send.assert_called_once()
            self.assertEqual(output.read_text().splitlines(), ["pr=52", "head="+PR_HEAD])

    @patch("submit.remote", return_value=BASE)
    @patch("submit.ledger")
    @patch("submit.find_branch")
    @patch("submit.request")
    def test_star_drop_prevents_branch_or_pr(self, request, branch, ledger, remote):
        self.candidate.update(issue=ISSUE["number"], suggestions=dict(description=None))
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
        for result, pr, expected in (("ready", "52", "已创建收录 PR #52，未自动合并，已转交维护者审核。"), ("ready", "bad", form.REPLIES["failed"]),
                                     ("stars", "", form.REPLIES["stars"].format(minimum=500)), ("existing", "", form.REPLIES["existing"]),
                                     ("@untrusted", "", form.REPLIES["failed"])):
            with patch.dict(os.environ, GH_TOKEN="fake", RESULT=result, PR_NUMBER=pr):
                form.respond()
                self.assertEqual(request.call_args.args[0], "issues/47/comments")
                self.assertIn(expected, request.call_args.args[1]["body"])
