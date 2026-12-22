"""Turn a single public repository request into a reviewed discovery plan."""
import os
from pathlib import Path
import re
import sys
import tempfile
import time

from candidates import eligible, remaining
from classification import decide
from discover import (WORK, binding, cli, guard, known, proposal, recheck, record_limit, save, save_report, snapshot)
from discovery_state import Budget, STATE, ledger, restore
from policy import check, load, parse
from quality import select
from registry import LOCK, SOURCE, STATE_LIMIT, acquire, git

TITLE = "[收录]"
FIELD = "### GitHub 仓库地址"
# Only this single field is machine input. Other fields are reviewer notes.
URL = re.compile(r"https://github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100})/?")
REPLIES = {
    "invalid": "请在表单第一栏填写一个公开 GitHub 仓库的完整地址，例如 `https://github.com/owner/repo`。",
    "existing": "该仓库已收录，无需重复申请。",
    "open": "已有该仓库的收录 PR，等待维护者审核。",
    "blocked": "该仓库曾被拒绝、撤下或仍处于冷却期，请等待维护者复核。",
    "quota": "自动投稿名额已用完，请等待维护者处理。",
    "cooldown": "GitHub 请求正在冷却，本轮已暂停。请稍后重新打开申请。",
    "license": "仓库状态或许可未满足自动投稿条件，需要人工核对。",
    "category": "暂时无法可靠判断分类，请维护者参考申请中的建议进行复核。",
    "manual": "暂时无法验证稳定版附件或下载规则，请维护者人工复核。",
    "failed": "本轮自动处理未完成，请维护者检查工作流记录和现有 PR。",
}


def event_issue():
    event = parse(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    issue = event["issue"]
    check(event["action"] in ("opened", "reopened") and event["repository"]["id"] == int(SOURCE)
          and type(issue["number"]) is int and issue["number"] > 0 and "pull_request" not in issue
          and issue["title"].startswith(TITLE) and issue["user"]["type"] == "User")
    return issue


def repository(body):
    text = (body or "").replace("\r\n", "\n").strip()
    first = text.split("\n### ", 1)[0].splitlines()
    if not first or first[0] != FIELD or text.splitlines().count(FIELD) != 1:
        return None
    match = URL.fullmatch("\n".join(first[1:]).strip())
    if not match or match[1].split("/")[1] in (".", ".."):
        return None
    return match[1]


def current(issue, budget):
    live = budget.api("issues/"+str(issue["number"]))
    check(live["state"] == "open" and "pull_request" not in live
          and all(live[k] == issue[k] for k in ("number", "title", "body"))
          and live["user"]["id"] == issue["user"]["id"], "issue closed or changed")


def verify_issue(plans, budget):
    issue = event_issue()
    name = repository(issue["body"])
    check(len(plans) == 1 and plans[0]["issue"] == issue["number"]
          and name and name.lower() == plans[0]["name"].lower(), "wrong issue candidate")
    current(issue, budget)


def review(tmp):
    from submit import scope
    guard()
    policy = load()
    scope(policy, None)
    issue = event_issue()
    name = repository(issue["body"])
    if not name:
        return "invalid"
    budget = Budget()
    sha, previous_catalog, old = snapshot(tmp)
    identity = binding(git("rev-parse", "HEAD"), old)
    now = int(time.time())
    state = dict(identity, timestamp=now, catalog_sha=sha)
    with record_limit(WORK, identity, budget):
        previous = restore(budget.api, identity, now, sys.maxsize)
        if max(budget.cooldown, previous["cooldown"]) > time.time():
            return "cooldown"
        current(issue, budget)
        tool = acquire(tmp, parse(LOCK.read_bytes()))
        ranking = policy["quality"]["mode"] == "active"
        result = cli(tool, dict(version=1, mode="inspect", repositories=[name], quality=ranking), budget)
        if result["status"] == "existing":
            return "existing"
        if budget.cooldown > time.time():
            return "cooldown"
        if not result.get("sample") or not result.get("id"):
            return "failed"
        sample, rid = result["sample"], result["id"]
        check(result["name"].lower() == name.lower() and sample["repository"]["id"] == rid)
        now = int(time.time())
        history = ledger(budget.api, known(old), previous.get("history", {}), int(os.environ["BOT_ID"]), now)
        reason = eligible(policy, rid, now, history)
        if reason != "eligible":
            return {"already registered": "existing", "open": "open"}.get(reason, "blocked")
        if result["status"] in ("invalid", "deferred"):
            return "failed"
        if sample.get("license") not in policy["discovery"]["licenses"] or sample.get("archived") or sample.get("fork"):
            return "license"
        if not result.get("package") or ranking and "observation" not in result:
            return "manual"
        decision, proof = decide(policy, sample)
        if not decision["category"]:
            return "category"
        slots = remaining(policy["submission"], history, now)
        if not slots:
            return "quota"
        row = dict(id=rid, sample=sample, category=decision["category"], class_proof=proof, conflict=False)
        if ranking:
            row.update(observation=result["observation"], candidate={})
        plan = proposal(tool, row, None, old["categories"], policy, budget)
        if not plan:
            return "manual"
        if ranking:
            plan["aggregate"] = recheck(tool, plan, previous_catalog, budget)
            if not select([plan], policy, history, now, old, slots):
                return "manual"
        plan["issue"] = issue["number"]
        verify_issue([plan], budget)
        if budget.cooldown > time.time():
            return "cooldown"
        WORK.mkdir(exist_ok=True)
        state.update(history=history, cooldown=budget.cooldown)
        save(WORK/STATE, state, STATE_LIMIT)
        save_report(dict(identity=identity, catalog_sha=sha, counts={}, pool=[], plans=[plan],
                         observed=now, slots=slots, remaining=budget.left, deadline=budget.deadline))
        return "ready"


def respond():
    from submit import request
    issue = event_issue()
    status = os.environ.get("RESULT")
    pr = os.environ.get("PR_NUMBER", "")
    if status == "ready" and re.fullmatch("[1-9][0-9]*", pr):
        message = "已创建草稿 PR #"+pr+"，请等待维护者审核。"
    else:
        message = REPLIES.get(status, REPLIES["failed"])
    budget = Budget()
    current(issue, budget)
    request(f"issues/{issue['number']}/comments", dict(body=message), os.environ["GH_TOKEN"], budget)


if __name__ == "__main__":
    if sys.argv[1] == "review":
        with tempfile.TemporaryDirectory() as folder:
            result = review(Path(folder))
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as output:
            print("result="+result, file=output)
    elif sys.argv[1] == "respond":
        respond()
