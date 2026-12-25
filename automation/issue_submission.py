"""Turn a single public repository request into a reviewed discovery plan."""
import base64
import binascii
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unicodedata

from candidates import day, eligible, remaining
from classification import decide
from discover import (BaselineChanged, WORK, binding, cli, guard, issue_run, known, proposal, recheck, record_limit, save, save_report, snapshot)
from discovery_state import Budget, PAGE_SIZE, STATE, epoch, ledger, restore
from model import encode
from policy import ROOT, check, load, parse
from quality import select
from registry import LOCK, SOURCE, STATE_LIMIT, acquire, git

ACTIONS_BOT_ID = 41898282
LEGACY_QUOTA = "自动投稿名额已用完，请等待维护者处理。"
MAX_BASELINE_RETRIES = 3
QUEUE_MARKER = "<!-- registry-quota:"
TITLE = "[收录]"
MIN_ISSUE_STARS = 500
MITNC = "LicenseRef-MITNC-1.0"
FIELD = "### GitHub 仓库地址"
FIELDS = {"建议分类": "category", "应用简介": "description", "GitHub 图标地址": "icon"}
RAW = "https://raw.githubusercontent.com/"
# Match the desktop prefill rules. The Issue remains independently editable.
DESCRIPTION_MARKUP = re.compile(
    r"(?i)[@<>$\x60\[\]]|://|www\.|^#{1,6} |^([-+*]|[0-9]+[.)]) |"
    r"^~~~|^((- *){3,}|(_ *){3,}|(\* *){3,})$|"
    r"\*[^*]+\*|~[^~]+~|__.+__|(^|[^a-z0-9])_[^_]+_($|[^a-z0-9])")
DESCRIPTION_HOST = re.compile(r"(?i)\b([a-z0-9-]+\.)+[a-z]{2,63}\b[/:?#]?", re.ASCII)
FRAMEWORK_NAMES = {"node.js", "asp.net"}
URL = re.compile(r"(?ai:https://github\.com/)([A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100})/?")
REPLIES = {
    "invalid": "请在表单第一栏填写一个公开 GitHub 仓库的完整地址，例如 `https://github.com/owner/repo`。",
    "existing": "该仓库已收录，无需重复申请。",
    "open": "已有该仓库的收录 PR，等待维护者审核。",
    "blocked": "该仓库曾被拒绝、撤下或仍处于冷却期，请等待维护者复核。",
    "quota": "自动投稿名额已满，申请已排队。北京时间次日 08:00 起按申请顺序重试，无需重新提交。",
    "cooldown": "GitHub 请求正在冷却，本轮已暂停。请稍后重新打开申请。",
    "license": "仓库状态或许可未满足自动投稿条件，需要人工核对。",
    "stars": f"未能确认该仓库达到 {MIN_ISSUE_STARS} Star，已保留申请，等待维护者人工审核。不会自动创建 PR。",
    "category": "暂时无法可靠判断分类，请维护者参考申请中的建议进行复核。",
    "manual": "暂时无法验证稳定版附件或下载规则，请维护者人工复核。",
    "failed": "本轮自动处理未完成，请维护者检查工作流记录和现有 PR。",
}


def issue_key(issue):
    fields = [issue["number"], issue["user"]["id"], issue["title"], issue["body"]]
    return str(issue["number"]) + ":" + hashlib.sha256(encode(fields).encode()).hexdigest()


def quota_message(issue):
    return REPLIES["quota"] + "\n\n" + QUEUE_MARKER + issue_key(issue) + " -->"


def baseline_message(issue, attempt):
    return (f"审核期间源仓库或发布目录发生变化，将在下次定时检查时重新审核（第 {attempt}/{MAX_BASELINE_RETRIES} 次重试）。"
            f"\n\n<!-- registry-baseline:{issue_key(issue)}:{attempt} -->")


def latest_reply(issue, api):
    # Only our latest Actions reply can enqueue this Issue. A later result
    # (including manual review) supersedes the old quota message.
    pages = (issue["comments"] + PAGE_SIZE - 1) // PAGE_SIZE
    for page in range(pages, 0, -1):
        comments = api(f"issues/{issue['number']}/comments?per_page={PAGE_SIZE}&page={page}")
        for comment in reversed(comments):
            if comment["user"]["id"] != ACTIONS_BOT_ID or comment["user"]["type"] != "Bot":
                continue
            return comment


def baseline_attempt(issue, body):
    for attempt in range(1, MAX_BASELINE_RETRIES + 1):
        if body == baseline_message(issue, attempt):
            return attempt
    return 0


def queued(issue, api, now):
    reply = latest_reply(issue, api)
    if not reply:
        return False
    body = reply["body"].replace("\r\n", "\n")
    if baseline_attempt(issue, body):
        return True
    return (body in (LEGACY_QUOTA, quota_message(issue))
            and day(epoch(reply["created_at"])) < day(now))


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


def icon_url(name, value):
    # Never dereference form input. Only the publisher may fetch these files.
    if len(value) > 1024:
        return None
    if value.startswith(RAW):
        parts = value[len(RAW):].split("/")
    elif value.startswith("https://github.com/"):
        parts = value[len("https://github.com/"):].split("/")
        if len(parts) < 5 or parts.pop(2) not in ("blob", "raw"):
            return None
    else:
        return None
    if (len(parts) < 4 or "/".join(parts[:2]).lower() != name.lower()
            or any(p in (".", "..") or not re.fullmatch(r"[A-Za-z0-9_.-]+", p) for p in parts)
            or not parts[-1].lower().endswith((".png", ".jpg", ".jpeg", ".svg", ".ico"))):
        return None
    address = RAW + "/".join(parts)
    return address if len(address) <= 1024 else None


def suggestions(body, name):
    """Missing fields are absent, supplied but rejected fields are null."""
    hints = {}
    seen = set()
    for section in body.replace("\r\n", "\n").split("\n### ")[1:]:
        heading, _, value = section.partition("\n")
        key = FIELDS.get(heading.strip())
        if not key:
            continue
        value = value.strip()
        if key in seen:
            hints[key] = None
            continue
        seen.add(key)
        if not value or value == "_No response_":
            continue
        hints[key] = None
        if any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in value):
            continue
        if key == "category":
            categories = parse((ROOT/"catalog.source.json").read_bytes())["categories"]
            matches = {c["id"] for c in categories if value.casefold() in (c["id"].casefold(), c["name"].casefold())}
            if len(matches) == 1:
                hints[key] = matches.pop()
        elif key == "description":
            text = " ".join(value.split())
            if (len(text) <= 120 and not DESCRIPTION_MARKUP.search(text)
                    and all(m[0].lower() in FRAMEWORK_NAMES for m in DESCRIPTION_HOST.finditer(text))):
                hints[key] = text
        else:
            hints[key] = icon_url(name, value)
    return hints


def current(issue, budget):
    live = budget.api("issues/"+str(issue["number"]))
    check(live["state"] == "open" and "pull_request" not in live and not live.get("locked")
          and not any(label["name"] == "rejected" for label in live.get("labels", []))
          and all(live[k] == issue[k] for k in ("number", "title", "body"))
          and live["user"]["id"] == issue["user"]["id"], "issue closed or changed")


def verify_issue(plans, budget):
    issue = event_issue(budget)
    name = repository(issue["body"])
    check(len(plans) == 1 and plans[0]["issue"] == issue["number"]
          and name and name.lower() == plans[0]["name"].lower(), "wrong issue candidate")
    hints = suggestions(issue["body"], name)
    check(plans[0].get("suggestions", {}) == hints, "changed issue suggestions")
    if "issue_category" in plans[0]:
        check(plans[0]["issue_category"] == hints.get("category"), "issue category changed")
    return name


def confirmed_repository(budget, name, rid):
    """Use the live repository behind the validated Issue URL, never applicant or report data."""
    try:
        repo = budget.get("repos/" + name)
    except (ValueError, subprocess.TimeoutExpired):
        return None
    if (isinstance(repo, dict) and type(repo.get("id")) is int and str(repo["id"]) == rid
            and isinstance(repo.get("full_name"), str) and repo["full_name"].lower() == name.lower()
            and type(repo.get("stargazers_count")) is int and repo["stargazers_count"] >= MIN_ISSUE_STARS):
        return repo
    return None


def confirmed_for_merge(budget, name, plan, licenses):
    repo = confirmed_repository(budget, name, plan["id"])
    if not repo or any(repo.get(key) is not False for key in ("archived", "fork", "private")):
        return False
    current = (repo.get("license") or {}).get("spdx_id")
    sample = plan["sample"]
    if sample.get("license") != MITNC:
        return current != MITNC and current in licenses
    # The pinned CLI has checked the frozen terms during inspection and independent verification.
    # The last read must match the exact file included in that evidence, including attribution.
    if MITNC not in licenses or current not in ("NOASSERTION", "Other", "MITNC-1.0", MITNC):
        return False
    expected = sample.get("license_sha256")
    if not expected:
        return False
    try:
        file = budget.get("repos/"+name+"/license")
        if file.get("encoding") != "base64" or not file.get("content"):
            return False
        raw = base64.b64decode(file["content"].replace("\n", "").replace("\r", ""), validate=True)
    except (ValueError, subprocess.TimeoutExpired, binascii.Error):
        return False
    return hashlib.sha256(raw).hexdigest() == expected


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
        if os.environ["GITHUB_EVENT_NAME"] == "schedule":
            # Stop before upstream discovery if the queue is still blocked.
            if not queued(issue, budget.api, now):
                return ""
            history = ledger(budget.api, known(old), previous.get("history", {}), int(os.environ["BOT_ID"]), now)
            check(history["complete"], "incomplete submission history")
            if not remaining(policy["submission"], history, now, issue=True):
                return "quota"
            previous["history"] = history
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
        check(history["complete"], "incomplete submission history")
        reason = eligible(policy, rid, now, history)
        if reason != "eligible":
            return {"already registered": "existing", "open": "open"}.get(reason, "blocked")
        if result["status"] in ("invalid", "deferred"):
            return "failed"
        if not confirmed_repository(budget, name, rid):
            return "stars"
        if budget.cooldown > time.time():
            return "cooldown"
        if sample.get("license") not in policy["discovery"]["licenses"] or sample.get("archived") or sample.get("fork"):
            return "license"
        if not result.get("package") or ranking and "observation" not in result:
            return "manual"
        hints = suggestions(issue["body"], name)
        decision, proof = decide(policy, sample, hints)
        if not decision["category"]:
            return "category"
        slots = remaining(policy["submission"], history, now, issue=True)
        if not slots:
            return "quota"
        row = dict(id=rid, sample=sample, category=decision["category"], class_proof=proof, conflict=False)
        if ranking:
            row.update(observation=result["observation"], candidate={})
        plan = proposal(tool, row, None, old["categories"], policy, budget, hints=hints)
        if not plan:
            return "manual"
        plan.update(issue=issue["number"], suggestions=hints)
        if decision["rule"] == "issue":
            plan["issue_category"] = decision["category"]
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
    scheduled = os.environ["GITHUB_EVENT_NAME"] == "schedule"
    if scheduled and status in ("cooldown", "", None):
        return
    budget = Budget()
    issue = event_issue(budget)
    pr = os.environ.get("PR_NUMBER", "")
    if status == "ready" and re.fullmatch("[1-9][0-9]*", pr):
        message = "已创建收录 PR #"+pr+"，未自动合并，已转交维护者审核。"
    else:
        message = REPLIES.get(status, REPLIES["failed"])
    if status in ("quota", "baseline"):
        attempt = 0
        if scheduled:
            reply = latest_reply(issue, budget.api)
            if not reply:
                return
            body = reply["body"].replace("\r\n", "\n")
            attempt = baseline_attempt(issue, body)
            if not attempt and (status == "quota" or body not in (LEGACY_QUOTA, quota_message(issue))):
                return
        if status == "quota":
            message = quota_message(issue)
        elif attempt < MAX_BASELINE_RETRIES:
            message = baseline_message(issue, attempt + 1)
        else:
            message = "多次审核期间源仓库或发布目录仍在变化，已停止自动重试，请维护者检查发布状态。"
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
            try:
                result = review(Path(folder))
            except BaselineChanged:
                result = "baseline"
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as output:
            print("result="+result, file=output)
    elif sys.argv[1] == "respond":
        respond()
