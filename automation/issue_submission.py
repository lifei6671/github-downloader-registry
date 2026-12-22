"""Turn a single public repository request into a reviewed discovery plan."""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from candidates import day, eligible, remaining
from classification import decide
from discover import (WORK, binding, cli, guard, issue_run, known, proposal, recheck, record_limit, save, save_report, snapshot)
from discovery_state import Budget, PAGE_SIZE, STATE, epoch, ledger, restore
from model import encode
from policy import ROOT, check, load, parse
from quality import select
from registry import LOCK, SOURCE, STATE_LIMIT, acquire, git

MIN_ISSUE_STARS = 500
ACTIONS_BOT_ID = 41898282
LEGACY_QUOTA = "自动投稿名额已用完，请等待维护者处理。"
QUEUE_MARKER = "<!-- registry-quota:"
TITLE = "[收录]"
FIELD = "### GitHub 仓库地址"
CATEGORY_FIELD = "建议分类"
URL = re.compile(r"https://github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100})/?")
REPLIES = {
    "stars": f"未能确认该仓库达到 {MIN_ISSUE_STARS} Star，已保留申请，等待维护者人工审核。不会自动创建 PR。",
    "invalid": "请在表单第一栏填写一个公开 GitHub 仓库的完整地址，例如 `https://github.com/owner/repo`。",
    "existing": "该仓库已收录，无需重复申请。",
    "open": "已有该仓库的收录 PR，等待维护者审核。",
    "blocked": "该仓库曾被拒绝、撤下或仍处于冷却期，请等待维护者复核。",
    "quota": "用户推荐的每日名额或待审 PR 名额已满。申请已排队，北京时间次日 8 点后自动重试，无需重新提交。",
    "cooldown": "GitHub 请求正在冷却，本轮已暂停。请稍后重新打开申请。",
    "license": "仓库状态或许可未满足自动投稿条件，需要人工核对。",
    "category": "未能自动判断分类，请在「建议分类」中填写已有分类的名称或 ID，再重新打开申请。",
    "manual": "暂时无法验证稳定版附件或下载规则，请维护者人工复核。",
    "failed": "本轮自动处理未完成，请维护者检查工作流记录和现有 PR。",
}


def issue_key(issue):
    fields = [issue["number"], issue["user"]["id"], issue["title"], issue["body"]]
    return str(issue["number"]) + ":" + hashlib.sha256(encode(fields).encode()).hexdigest()


def queued(issue, api, now):
    # Only our latest Actions reply can enqueue this Issue. A later result
    # (including manual review) supersedes the old quota message.
    pages = (issue["comments"] + PAGE_SIZE - 1) // PAGE_SIZE
    for page in range(pages, 0, -1):
        comments = api(f"issues/{issue['number']}/comments?per_page={PAGE_SIZE}&page={page}")
        for comment in reversed(comments):
            if comment["user"]["id"] != ACTIONS_BOT_ID or comment["user"]["type"] != "Bot":
                continue
            body = comment["body"]
            pending = body == LEGACY_QUOTA or body.endswith(QUEUE_MARKER + issue_key(issue) + " -->")
            return pending and day(epoch(comment["created_at"])) < day(now)
    return False


def next_retry(api, now):
    for page in range(1, 31):
        items = api(f"issues?state=open&sort=created&direction=asc&per_page={PAGE_SIZE}&page={page}")
        for issue in items:
            if ("pull_request" in issue or issue["state"] != "open" or issue["user"]["type"] != "User"
                    or not issue["title"].startswith(TITLE) or not issue["comments"]
                    or issue.get("locked") or any(label["name"] == "rejected" for label in issue["labels"])):
                continue
            if queued(issue, api, now):
                return issue_key(issue)
        if len(items) < PAGE_SIZE:
            return ""
    raise ValueError("incomplete Issue queue")


def event_issue(budget):
    if os.environ["GITHUB_EVENT_NAME"] == "schedule":
        key = os.environ["RETRY_ISSUE"]
        check(issue_run() and re.fullmatch(r"[1-9][0-9]*:[a-f0-9]{64}", key), "invalid Issue retry")
        issue = budget.api("issues/" + key.split(":")[0])
        check(issue["state"] == "open" and "pull_request" not in issue and not issue.get("locked")
              and not any(label["name"] == "rejected" for label in issue.get("labels", []))
              and issue["user"]["type"] == "User" and issue["title"].startswith(TITLE)
              and issue_key(issue) == key, "issue closed or changed")
        return issue
    event = parse(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    issue = event["issue"]
    check(event["action"] in ("opened", "reopened") and event["repository"]["id"] == int(SOURCE)
          and type(issue["number"]) is int and issue["number"] > 0 and "pull_request" not in issue
          and issue["title"].startswith(TITLE) and issue["user"]["type"] == "User")
    current(issue, budget)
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


def suggested_category(body):
    sections = body.replace("\r\n", "\n").split("\n### ")[1:]
    values = [value.strip() for heading, _, value in (s.partition("\n") for s in sections)
              if heading.strip() == CATEGORY_FIELD]
    if len(values) != 1 or not values[0] or values[0] == "_No response_":
        return None
    value = values[0].casefold()
    categories = parse((ROOT/"catalog.source.json").read_bytes())["categories"]
    matches = {c["id"] for c in categories if value in (c["id"].casefold(), c["name"].casefold())}
    return matches.pop() if len(matches) == 1 else None


def current(issue, budget):
    live = budget.api("issues/"+str(issue["number"]))
    check(live["state"] == "open" and "pull_request" not in live
          and all(live[k] == issue[k] for k in ("number", "title", "body"))
          and live["user"]["id"] == issue["user"]["id"], "issue closed or changed")


def verify_issue(plans, budget):
    issue = event_issue(budget)
    name = repository(issue["body"])
    check(len(plans) == 1 and plans[0]["issue"] == issue["number"]
          and name and name.lower() == plans[0]["name"].lower(), "wrong issue candidate")
    if "issue_category" in plans[0]:
        check(plans[0]["issue_category"] == suggested_category(issue["body"]), "issue category changed")
    return name


def confirmed_stars(budget, name, rid):
    """Use the live repository behind the validated Issue URL, never applicant or report data."""
    try:
        repo = budget.get("repos/" + name)
    except (ValueError, subprocess.TimeoutExpired):
        return False
    return (isinstance(repo, dict) and type(repo.get("id")) is int and str(repo["id"]) == rid
            and isinstance(repo.get("full_name"), str) and repo["full_name"].lower() == name.lower()
            and type(repo.get("stargazers_count")) is int and repo["stargazers_count"] >= MIN_ISSUE_STARS)


def review(tmp):
    from submit import scope
    guard()
    policy = load()
    scope(policy, None)
    budget = Budget()
    issue = event_issue(budget)
    name = repository(issue["body"])
    if not name:
        return "invalid"
    sha, previous_catalog, old = snapshot(tmp, for_submission=True)
    identity = binding(git("rev-parse", "HEAD"), old)
    now = int(time.time())
    state = dict(identity, timestamp=now, catalog_sha=sha)
    with record_limit(WORK, identity, budget):
        previous = restore(budget.api, identity, now, sys.maxsize)
        if max(budget.cooldown, previous["cooldown"]) > time.time():
            return "cooldown"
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
        if not confirmed_stars(budget, name, rid):
            return "stars"
        if result["status"] in ("invalid", "deferred"):
            return "failed"
        if sample.get("license") not in policy["discovery"]["licenses"] or sample.get("archived") or sample.get("fork"):
            return "license"
        if not result.get("package") or ranking and "observation" not in result:
            return "manual"
        decision, proof = decide(policy, sample, suggested_category(issue["body"]))
        if not decision["category"]:
            return "category"
        slots = remaining(policy["submission"], history, now, issue=True)
        if not slots:
            return "quota"
        row = dict(id=rid, sample=sample, category=decision["category"], class_proof=proof, conflict=False)
        if decision["rule"] == "issue":
            row["issue_category"] = decision["category"]
        if ranking:
            row.update(observation=result["observation"], candidate={})
        plan = proposal(tool, row, None, old["categories"], policy, budget)
        if not plan:
            return "manual"
        plan["issue"] = issue["number"]
        if "issue_category" in row:
            plan["issue_category"] = row["issue_category"]
        if ranking:
            plan["aggregate"] = recheck(tool, plan, previous_catalog, budget)
            if not select([plan], policy, history, now, old, slots):
                return "manual"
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
    status = os.environ.get("RESULT")
    if os.environ["GITHUB_EVENT_NAME"] == "schedule" and status in ("quota", "cooldown", ""):
        return
    budget = Budget()
    issue = event_issue(budget)
    pr = os.environ.get("PR_NUMBER", "")
    if status == "ready" and re.fullmatch("[1-9][0-9]*", pr):
        message = "已创建收录 PR #"+pr+"，请等待维护者审核。"
    else:
        message = REPLIES.get(status, REPLIES["failed"])
    if status == "quota":
        message += "\n\n" + QUEUE_MARKER + issue_key(issue) + " -->"
    request(f"issues/{issue['number']}/comments", dict(body=message), os.environ["GH_TOKEN"], budget)


if __name__ == "__main__":
    if sys.argv[1] == "queue":
        guard()
        check(issue_run() and os.environ["GITHUB_EVENT_NAME"] == "schedule")
        key = next_retry(Budget().api, int(time.time()))
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as output:
            print("retry="+key, file=output)
    elif sys.argv[1] == "review":
        with tempfile.TemporaryDirectory() as folder:
            result = review(Path(folder))
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as output:
            print("result="+result, file=output)
    elif sys.argv[1] == "respond":
        respond()
