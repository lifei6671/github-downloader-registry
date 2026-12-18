import io
import json
import os
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from datetime import datetime, timezone

import health as h

SHA = "a"*64
SNAP = "b"*64
NOW = int(time.time())
SOURCE = json.loads(Path("catalog.source.json").read_bytes())["catalog_id"]
REQUEST = dict(catalog_id=SOURCE, revision=3, snapshot_hash=SNAP, catalog_commit=SHA)
RUN = dict(run_number=2, id=22, head_branch="master", path=h.WORKFLOW, head_sha=SHA,
           event="workflow_dispatch", actor=dict(id=h.OWNER), run_attempt=1,
           head_repository=dict(id=int(h.SOURCE)), status="completed", conclusion="success",
           created_at=datetime.fromtimestamp(NOW, timezone.utc).isoformat())


def state():
    return dict(state_version=1, schema_version=1, match_version=1, source_repo_id=h.SOURCE,
                owner_id=str(h.OWNER), **REQUEST, replay=False, entries=[],
                checker_version=h.checker(), run_started_at=NOW-60, run_completed_at=NOW,
                global_cooldown_until=0)


def pack(name, obj, extra=False):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr(name, json.dumps(obj))
        if extra:
            z.writestr("../escape", "empty")
    return data.getvalue()


class Health(unittest.TestCase):
    def test_sources(self):
        self.assertTrue(h.trusted(RUN, NOW))
        for values in [dict(run_attempt=2), dict(head_branch="wrong"), dict(event="pull_request"),
                       dict(path=h.REPAIR), dict(head_repository={"id": 1}), dict(actor={"id": 1}),
                       dict(status="in_progress"), dict(head_sha=""), dict(head_repository=None)]:
            self.assertFalse(h.trusted(dict(RUN, **values), NOW))
        self.assertFalse(h.trusted(RUN, NOW+h.MAX_AGE+1))
        h.validate_state(state(), REQUEST, NOW)
        for values in [dict(source_repo_id="wrong"), dict(catalog_id="other"),
                       dict(revision=4), dict(replay=True), dict(run_completed_at=NOW+1),
                       dict(snapshot_hash=SHA), dict(entries=[dict(package_id="github:1",failure_count="oops")]), dict(entries=[{}]*1001), dict(global_cooldown_until=-1)]:
            with self.assertRaises((ValueError, KeyError)):
                h.validate_state(dict(state(), **values), REQUEST, NOW)

    def test_artifact(self):
        item = dict(workflow_run=dict(id=22), name="health-state", id=10, expired=False, size_in_bytes=10)
        body = pack(h.STATE, state())
        def api(path, raw=False):
            return body if raw else {"artifacts": [item]}
        self.assertEqual(h.artifact(api, RUN, "health-state"), state())
        for body in [pack(h.STATE, state(), True), pack("../"+h.STATE, state()),
                     pack(h.STATE, "a"*h.STATE_LIMIT)]:
            with self.assertRaises(ValueError):
                h.artifact(api, RUN, "health-state")
        body = pack(h.STATE, state())
        for change in [dict(expired=True), dict(workflow_run={"id": 11}), dict(size_in_bytes=h.STATE_LIMIT*2)]:
            item.update(change)
            with self.assertRaises(ValueError):
                h.artifact(api, RUN, "health-state")

    def test_resume(self):
        def api(path):
            if path.startswith("actions/artifacts?"):
                return dict(artifacts=[dict(name="health-state",expired=False,workflow_run={"id":i}) for i in (22,33)])
            skipped = [dict(RUN,id=n,run_number=n,conclusion="skipped") for n in range(4,12)]
            return {"workflow_runs": [*skipped, RUN,dict(RUN, id=33, run_number=3, conclusion="failure")]}
        def result(read, run, name):
            return dict(state(), global_cooldown_until=NOW+60 if run["id"]==33 else 0)
        with patch("health.artifact", side_effect=result):
            checkpoint, cool, run = h.restore(api, REQUEST, NOW, 13)
            self.assertEqual((checkpoint, cool, run["id"]), (state(), NOW+60, 22))
            self.assertEqual(h.restore(api, REQUEST, NOW, 2), (None, 0, None))
        with patch("health.artifact", side_effect=ValueError):
            self.assertEqual(h.restore(api, REQUEST, NOW, 13), (None, 0, None))
        with patch("health.artifact", return_value=dict(state(), checker_version="old")):
            self.assertIsNone(h.restore(api, REQUEST, NOW, 13)[0])

    def test_list(self):
        source = dict(packages=[dict(id="github:1")])
        self.assertEqual(h.select_ids("github:1, github:1",source), ["github:1"])
        for raw in ["github:1,", "https://github.com/example", "github:2", ",".join(["github:1"]*151)]:
            with self.assertRaises(ValueError):
                h.select_ids(raw, source)

    def test_permissions(self):
        flow = Path(h.WORKFLOW).read_text(encoding="utf8")
        for word in ("contents: write","statuses: write","secrets.","pull_request_target","APP_TOKEN"):
            self.assertNotIn(word, flow)
        env = dict(GITHUB_WORKFLOW_REF=h.REPO+"/"+h.WORKFLOW+"@"+h.HEAD,
                   GITHUB_REPOSITORY=h.REPO, GITHUB_REPOSITORY_ID=h.SOURCE,
                   GITHUB_SHA=SHA, GITHUB_REF=h.HEAD, GITHUB_RUN_ATTEMPT="1",
                   GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_ACTOR_ID=str(h.OWNER))
        with patch("health.git", return_value=SHA), patch("health.remote", return_value=SHA):
            with patch.dict(os.environ,env):
                h.guard(h.WORKFLOW)
            for key in env:
                with patch.dict(os.environ,dict(env, **{key:"0"})), self.assertRaises(ValueError):
                    h.guard(h.WORKFLOW)

    def test_control_budget(self):
        budget = h.Budget(500)
        with patch("discovery_state.time.sleep"):
            budget.charge(h.CONTROL)
            budget.charge(469)
            budget.charge()
            with self.assertRaises(ValueError):
                budget.charge()
            self.assertEqual(budget.left,0)
        budget = h.Budget()
        budget.cooldown = NOW + h.MIN_INTERVAL
        with self.assertRaises(ValueError):
            budget.charge()

    def test_delayed_run_and_missing_upload(self):
        def api(path):
            if path.startswith("actions/artifacts?"):
                return dict(artifacts=[dict(name="health-state",expired=False,workflow_run={"id":22})])
            return dict(workflow_runs=[dict(RUN, id=33,run_number=3,conclusion="failure"),RUN])
        later = NOW + 2*h.MIN_INTERVAL
        newer = dict(REQUEST,revision=4,snapshot_hash=SHA)
        with patch("health.artifact",return_value=state()):
            checkpoint, _, run = h.restore(api, newer, later, 4)
            self.assertEqual(run["id"],22)
            self.assertEqual(checkpoint["revision"],3)
            self.assertEqual(checkpoint["snapshot_hash"],SNAP)
            self.assertIsNone(h.restore(api, newer, NOW+h.MAX_AGE+1, 5)[0])

    def test_publish_priority(self):
        active = dict(workflow_runs=[dict(status="in_progress")])
        with patch.dict(os.environ,GITHUB_RUN_NUMBER="2"), patch("health.guard"), \
                patch("health.snapshot",return_value=(SHA,None,{})), \
                patch("health.base_request",return_value=REQUEST.copy()), \
                patch("health.Budget.api",return_value=active), patch("health.acquire") as tool:
            with self.assertRaisesRegex(ValueError,"publication takes priority"):
                h.scan(Path("."))
            tool.assert_not_called()
