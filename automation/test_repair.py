import base64
import copy
import hashlib
import os
import unittest
from unittest.mock import Mock, patch

import repair as r
from discovery_state import record
from test_discovery_state import proposal, BASE, HEAD, BOT, RID, NOW, WHEN
from test_health import RUN, REQUEST, state, NOW as CHECKED
from test_submit import simulated_env

FP = "f"*64
PROFILE = "windows"
PKG = "github:"+RID
NAME = "test/tool"
PATH = "packages/"+NAME+".json"
BRANCH = r.REPAIR_PREFIX+RID


def trial():
    track = dict(profile_id=PROFILE, target_at=CHECKED-2*r.MIN_INTERVAL, last_target="@a [x](https://bad)",
                 last_tag="v1", first_seen_at=CHECKED-r.MIN_INTERVAL, last_seen_at=CHECKED,
                 fingerprint=FP, problem="ambiguous", confirmed=True)
    row = dict(target=["x"], tag="v2", hits=["x"], missing=[], extra=[])
    return dict(id=RID, package=PKG, profile=PROFILE, fingerprint=FP, run=22, base=BASE,
                catalog=HEAD, tool="b"*64, definition=hashlib.sha256(b"test").hexdigest(),
                proof="a"*64, name=NAME, path=PATH, content="test", track=track, before=[row],
                after=[row], license="MIT", deadline=CHECKED+600, remaining=470,
                history=dict(known=[RID], records={}, complete=True))


def msg(plan):
    return r.REPAIR_STAMP+r.encode(r.stamp(plan))


@patch.dict(os.environ, dict(simulated_env(), REPAIR_WRITE="true", APP_TOKEN="mock"))
class Repairs(unittest.TestCase):
    def test_scope(self):
        self.assertFalse(r.writing(RID))
        with patch("repair.config",return_value=dict(dry_run=False, test_ids=[RID])):
            self.assertTrue(r.writing(RID))
            for key in ("REPAIR_WRITE", "GITHUB_ACTOR_ID", "TEST_ID"):
                with patch.dict(os.environ, {key:"0"}):
                    self.assertFalse(r.writing(RID))
            with patch.dict(os.environ, GITHUB_EVENT_NAME="schedule", REPAIR_ACTIVE="true"):
                self.assertFalse(r.writing(RID))
        flow = r.Path(r.REPAIR).read_text(encoding="utf8")
        review, submit = flow.split("\n  submit:")
        self.assertNotIn("secrets.", review)
        self.assertNotIn(": write", review)
        self.assertIn("group: registry-submissions", submit)
        self.assertLess(submit.index("repair.py prepare"),submit.index("create-github-app-token"))

    def test_evidence(self):
        s = state()
        item = dict(package_id=PKG, failure_count=0, package_hash=FP, result="abnormal", last_checked_at=CHECKED, last_success_at=CHECKED-2*r.MIN_INTERVAL,
                    next_due_at=CHECKED+r.MIN_INTERVAL,retry_at=0,poll_at=0,
                    profiles=[trial()["track"]])
        s["entries"] = [item]
        report = dict(s, items=[dict(item,status="abnormal")])
        with patch("repair.artifact",side_effect=[s,report]):
            found = r.evidence(lambda _: RUN, RUN["head_sha"], REQUEST, CHECKED, 22)
            self.assertEqual(len(found[2]),1)
        for value in [dict(head_sha=BASE),dict(conclusion="failure"),dict(head_branch="fork"),
                      dict(run_attempt=2),dict(path=r.REPAIR)]:
            with self.assertRaises(ValueError):
                r.evidence(lambda _: dict(RUN,**value),RUN["head_sha"],REQUEST,CHECKED,22)
        self.assertFalse(list(r.confirmed(s,dict(report,truncated=True),CHECKED)))
        self.assertFalse(list(r.confirmed(s,report,CHECKED+r.MIN_INTERVAL+1)))
        for invalid in (dict(confirmed=False),dict(first_seen_at=CHECKED),
                        dict(problem="locked_asset_changed"),dict(target_at=CHECKED)):
            item["profiles"] = [dict(trial()["track"],**invalid)]
            self.assertFalse(list(r.confirmed(s,report,CHECKED)))

    def test_rebuild(self):
        original = dict(name="preserve", profiles=[dict(id=PROFILE,rules=["old"]),dict(id="second")])
        published = copy.deepcopy(original)
        original["icon_url"] = "https://raw.githubusercontent.com/a/b/main/logo.png"
        self.assertEqual(r.published_fields(original), published)
        new = dict(name="other", profiles=[dict(id=PROFILE,rules=["new"],arch="other")])
        expected = copy.deepcopy(original)
        expected["profiles"][0]["rules"]=["new"]
        self.assertEqual(r.rebuild(original,new,PROFILE),expected)
        with self.assertRaises(ValueError):
            r.rebuild(original,original,PROFILE)
        self.assertNotIn("@a",r.body(trial()))
        self.assertNotIn("https://bad",r.body(trial()))

    def test_closed(self):
        pr = proposal()
        pr["head"]["ref"] = BRANCH
        pr.update(state="closed",closed_at=WHEN)
        data = r.encode(dict(repository=dict(id=RID))).encode()
        def api(path):
            if "/files?" in path:
                return [dict(filename=PATH,status="modified",sha=HEAD)]
            if path.startswith("git/blobs"):
                return dict(sha=HEAD,size=len(data),content=base64.b64encode(data),encoding="base64")
            return dict(sha=HEAD,author=dict(id=BOT),commit=dict(message=msg(trial())))
        closed = record(api,pr,BOT)
        self.assertEqual(closed["fingerprint"],FP)
        history = dict(known=[RID],complete=True,records={"1":closed})
        with self.assertRaises(ValueError):
            r.active(RID,FP,history,NOW)
        r.active(RID,"c"*64,history,NOW)
        for key in ("paths","previous_paths"):
            removed = dict(closed, open=True, ids=[], **{key:[PATH]})
            with self.assertRaises(ValueError):
                r.active(RID,"c"*64,dict(history,records={"1":removed}),NOW,PATH)
        for change in (dict(open=True),dict(fingerprint="")):
            with self.assertRaises(ValueError):
                r.active(RID,"c"*64,dict(history,records={"1":dict(closed,**change)}),NOW)
        with self.assertRaises(ValueError):
            r.active(RID,FP,dict(history,complete=False),NOW)

    @patch("repair.remote",return_value=HEAD)
    def test_branch(self, remote):
        plan = trial()
        budget = Mock()
        def api(path):
            if path.startswith("git/blobs"):
                return dict(content=base64.b64encode(b"test"))
            return dict(sha=HEAD,author=dict(id=BOT),parents=[dict(sha=BASE)],
                        commit=dict(message=msg(plan)),files=[dict(filename=PATH,sha=HEAD,status="modified")])
        budget.api.side_effect=api
        self.assertEqual(r.recover_branch(plan,budget,plan["history"]),HEAD)
        for key in ("content","path","base","proof"):
            with self.assertRaises(ValueError):
                r.recover_branch(dict(plan,**{key:"changed"}),budget,plan["history"])
        with self.assertRaises(ValueError):
            r.recover_branch(plan,budget,dict(records={"1":dict(branch=BRANCH, head=HEAD)}))

    @patch("repair.guard")
    @patch("repair.current")
    @patch("repair.writing",return_value=True)
    @patch("repair.TICKET")
    @patch("repair.request")
    @patch("repair.Budget")
    @patch("repair.reconcile")
    @patch("repair.recover_branch")
    def test_write(self, branch, reconcile, budget, request, ticket, *rest):
        ticket.read_bytes.return_value=r.encode(trial()).encode()
        reconcile.return_value=trial()["history"]
        budget.return_value.api.side_effect=lambda p: {"tree":{"sha":BASE}} if "git/commits" in p else []
        branch.side_effect=[None, HEAD]
        request.side_effect=[dict(sha=BASE),dict(sha=HEAD),{},dict(user=dict(id=BOT),head=dict(sha=HEAD),number=1)]
        r.submit()
        self.assertEqual([a.args[0] for a in request.call_args_list],["git/trees","git/commits","git/refs","pulls"])
        self.assertTrue(request.call_args.args[1]["draft"])
        self.assertEqual(request.call_args.args[1]["head"],BRANCH)
        request.reset_mock()
        branch.side_effect=[HEAD, HEAD]
        request.side_effect=TimeoutError
        with self.assertRaises(TimeoutError):
            r.submit()
        self.assertEqual(request.call_count,1)
        budget.return_value.api.side_effect=lambda p: [{}]
        branch.side_effect=[HEAD, HEAD]
        with self.assertRaises(ValueError):
            r.submit()
        self.assertEqual(request.call_count,1)

    @patch("repair.current")
    @patch("repair.build_plan")
    @patch("repair.evidence")
    @patch("repair.base_request")
    @patch("repair.snapshot")
    @patch("repair.git")
    def test_independent_validation(self, git, snapshot, binding, evidence, build, current):
        plan = trial()
        pr = proposal()
        pr["head"]["ref"] = BRANCH
        name = next(r.Path("packages").glob("*/*.json")).as_posix()
        tree = r.Path(".")
        plan.update(path=name, definition=r.digest(tree/name))
        snapshot.return_value = HEAD, None, {}
        choice = {key: plan[key] for key in ("package","profile","fingerprint")}
        evidence.return_value = plan["run"], {}, [choice]
        build.return_value = plan
        def validate():
            git.side_effect = [BASE, msg(plan), name]
            r.validate_repair(pr, PKG, BASE, HEAD, tree, None, BOT)
        validate()
        current.assert_called_once_with(plan)
        self.assertEqual(build.call_args.args[-1],r.parse((tree/name).read_bytes()))
        for key, value in (("proof","c"*64),("base",HEAD),("catalog",BASE),("tool","d"*64)):
            build.return_value = dict(plan, **{key:value})
            with self.assertRaises(ValueError):
                validate()
        build.return_value = plan
        for obj, key, value in ((pr["user"],"type","User"), (pr["user"],"id",BOT+1),
                                (pr["head"]["repo"],"id",1), (pr["head"],"ref",BRANCH+"1")):
            with patch.dict(obj,{key:value}), self.assertRaises(ValueError):
                validate()
        evidence.return_value = plan["run"], {}, []
        with self.assertRaises(ValueError):
            validate()
        current.assert_called_once()

    def test_changed_publication(self):
        plan = trial()
        with patch("repair.remote",side_effect=[BASE,HEAD]), patch("repair.digest",return_value=plan["tool"]):
            r.current(plan)
        for refs in ([HEAD],[BASE,BASE],[BASE,HEAD]):
            with patch("repair.remote",side_effect=refs), self.assertRaises(ValueError):
                r.current(plan)
        path = next(r.Path("packages").glob("*/*.json"))
        item = r.parse(path.read_bytes())
        selection = dict(package=item["id"])
        old = dict(packages=[dict(item, name="changed after publication")])
        with self.assertRaises(ValueError):
            r.location(old, selection)
