"""Review and create a single new package. No force updates or branch deletion."""
import base64
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from candidates import QuotaFull, confirmed_repository, enforce_active, remaining
from discover import (BaselineChanged, require_baseline, WORK, binding, guard, known, recheck, record_limit, snapshot, save, TEMP, MAX_REPORT,
                      POLICY, issue_run, warn_deferred, verify_candidate)
from discovery_state import SYNC_DEPTH, Budget, ledger, REPORT, PREFIX, STATE, MAX_AGE, epoch, unpack, OWNER, ISSUE_WORKFLOW, STAMP
from issue_submission import ACTIONS_BOT_ID, confirmed_for_merge, verify_issue
from model import encode
from policy import check, load, parse
from registry import REPO, LOCK, HEAD, CAT, SHA, PACKAGE, SOURCE, acquire, blob, fetch, git, remote, digest, CandidateDeferred

TICKET = TEMP / "proposal.json"
# Two ledger scans, duplicate query and PR creation. A new branch adds four
# Git calls, five branch checks and two Star checks. Reuse adds ten branch
# checks and one Star check. Issue submissions also verify the live Issue.
PLAN_REQUESTS = 15
ISSUE_REQUESTS = PLAN_REQUESTS + 4
BOT = re.compile(r"bot/discover/([1-9][0-9]{0,18})")
VALIDATION_INTERVAL = 15
VALIDATION_POLLS = 40


def scope(policy, rid):
    cfg = policy["submission"]
    event = os.environ.get("GITHUB_EVENT_NAME")
    if event == "issues" or issue_run():
        check(os.environ.get("GITHUB_WORKFLOW_REF") == REPO+"/"+ISSUE_WORKFLOW+"@"+HEAD
              and os.environ.get("ISSUE_SUBMISSIONS") == "true" and not cfg["dry_run"]
              and not cfg["test_ids"] and int(os.environ.get("BOT_ID") or 0) > 0,
              "issue submission disabled")
        return
    test_run = (event == "workflow_dispatch" and cfg["test_ids"] and
                os.environ.get("GITHUB_ACTOR_ID") == "3665700" and
                os.environ.get("GITHUB_WORKFLOW_REF") == REPO+"/.github/workflows/test-submission.yml@refs/heads/master")
    check(not cfg["dry_run"] and os.environ.get("DISCOVERY_WRITE") == "true" and
          (test_run or event == "schedule" and not cfg["test_ids"]) and
          int(os.environ.get("BOT_ID") or 0) > 0, "submission disabled")
    if cfg["test_ids"]:
        check(rid in cfg["test_ids"] and rid == os.environ.get("TEST_ID"), "outside selected test")
    else:
        check(not os.environ.get("TEST_ID"), "unexpected test id")


# Only deepen the shallow PR checkout for a master update. Fail closed if
# the original submission or its ancestry falls outside this window.
def submission_commit(pr, base, head):
    parents = git("show", "-s", "--format=%P", head).split()
    if parents == [base]:
        return head, base
    check(len(parents) == 2 and parents[1] == base, "expected merge of current master")
    fetch(f"refs/pull/{int(pr['number'])}/head", head, depth=SYNC_DEPTH)
    commit, baseline = parents
    while True:
        parents = git("show", "-s", "--format=%P", commit).split()
        check(len(parents) in (1, 2), "missing original bot submission")
        previous = parents[-1]
        check(previous != baseline and git("merge-base", previous, baseline) == previous,
              "unrelated submission baseline")
        if len(parents) == 1:
            return commit, previous
        commit, baseline = parents


def star_failure(cfg):
    return f"cannot confirm upstream identity and minimum {cfg['star_reference']} Star"


def validate_bot(pr, package, base, head, tree, tool, bot_id):
    check(bot_id and pr["user"]["type"] == "Bot" and pr["user"]["id"] == bot_id
          and pr["head"]["repo"]["id"] == int(SOURCE) and pr["head"]["ref"] == PREFIX+package.removeprefix("github:"),
          "untrusted bot submission")
    original, baseline = submission_commit(pr, base, head)
    msg = git("show", "-s", "--format=%B", original).splitlines()[-1]
    check(msg.startswith(STAMP), "missing review evidence")
    evidence = parse(msg[len(STAMP):])
    # Authenticate the historical report with its original lock. Re-sample
    # below using only the current trusted binary, policy and catalog.
    lock_hash = digest(LOCK) if original == head else hashlib.sha256(
        blob(baseline, LOCK.as_posix(), 64 << 10)).hexdigest()
    plan = verify_report(Budget().api, evidence, baseline, lock_hash)
    if original != head:
        path = plan["path"]
        check(re.fullmatch(PACKAGE, path) and git("diff", "--name-only", baseline, original) == path
              and git("ls-tree", original, "--", path) == git("ls-tree", head, "--", path),
              "updated bot definition differs from original")
        print("Revalidating original bot submission", original, baseline, "against", base, flush=True)
    path = git("diff", "--name-only", base, head)
    check(re.fullmatch(PACKAGE, path))
    proposal = parse((tree/path).read_bytes())
    rid = proposal["repository"]["id"]
    check(not Path(path).exists() and evidence["id"] == rid and
          digest(tree/path) == evidence["definition"] and plan["path"] == path,
          "bot may only add a new definition")
    policy = load()
    cfg = policy["discovery"]
    name = path[len("packages/"):-len(".json")]
    budget = Budget()
    check(confirmed_repository(budget, name, rid, cfg), star_failure(cfg))
    result = verify_candidate(tool, plan, proposal, name, budget, policy)
    sample = result["sample"]
    check(rid not in cfg["excluded"] and sample["license"] in cfg["licenses"], "policy changed")


def prepare(tmp):
    guard()
    policy = load()
    report = parse((WORK/REPORT).read_bytes())
    sha, previous, old = snapshot(tmp)
    identity = binding(git("rev-parse", "HEAD"), old)
    check(report["identity"] == identity, "review identity changed")
    require_baseline(report["catalog_sha"], sha)
    by_issue = issue_run()
    check(0 < len(report["plans"]) <= (1 if by_issue else policy["submission"]["max_new_prs_per_utc_day"]))
    tool = acquire(tmp, parse(LOCK.read_bytes()))
    state = parse((WORK/STATE).read_bytes())
    check(all(state.get(k) == v for k, v in identity.items()) and state["catalog_sha"] == sha
          and state["history"]["complete"] and not report["counts"].get("incomplete"))
    budget = Budget(report["remaining"], report["deadline"])
    with record_limit(WORK, identity, budget):
        budget.cooldown = state["cooldown"]
        now = int(time.time())
        before = budget.left
        history = ledger(budget.api, known(old), state["history"], int(os.environ["BOT_ID"]), now)
        ledger_cost = max(1, before - budget.left)
        if by_issue:
            verify_issue(report["plans"], budget)
        else:
            check(all("issue" not in p and "issue_category" not in p and "suggestions" not in p for p in report["plans"]))
        if policy["quality"]["mode"] == "active":
            from quality import select
            pool = sorted(report["plans"] + report["pool"], key=lambda p: p["original_rank"])
            selected = [p["id"] for p in report["plans"]]
            verified = select(pool, policy, history, report["observed"], old, report["slots"])
            check(selected == [p["id"] for p in verified], "selection changed")
            if len(selected) > remaining(policy["submission"], history, now, issue=by_issue):
                raise QuotaFull("quota reduced")
        approved = []
        for plan in report["plans"]:
            rid = plan["id"]
            scope(policy, rid)
            enforce_active(policy, rid, history, now, issue=by_issue)
            try:
                recheck(tool, plan, previous, budget)
            except CandidateDeferred as exc:
                if by_issue or os.environ["GITHUB_EVENT_NAME"] != "schedule":
                    raise
                warn_deferred(plan, exc)
                budget.charge(0)
                continue
            body(plan)
            previous_head = find_branch(budget.api, identity["base"], PREFIX+rid, plan)
            check(not previous_head or not any(p["head"] == previous_head for p in history["records"].values()),
                  "old branch retained")
            approved.append(plan)
        # Only remove failed members of the original selection. Never promote a reserve.
        check(approved, "no verified candidates remain; no write token requested")
        report["plans"] = approved
        require_baseline(identity["base"], remote(HEAD))
        require_baseline(sha, remote(CAT))
        reserve = PLAN_REQUESTS * len(report["plans"])
        if by_issue:
            reserve = ISSUE_REQUESTS + 2 * (ledger_cost - 1)
        check(budget.left >= reserve and budget.cooldown <= time.time() < budget.deadline,
              "insufficient submission budget")
        report["remaining"] = budget.left
        report["history"] = history
        save(TICKET, report)


def clean(value):
    text = " ".join(value.split()).replace("@", "＠").replace("<", "＜").replace(">", "＞")
    return re.sub(r"([\\*#`\[\]()!_|~])", r"\\\1", text.replace("://", "：//"))


def review_notes(plan, package):
    hints = plan.get("suggestions", {})
    lines = []
    if "category" in hints:
        if not hints["category"]:
            lines.append("建议分类无效，保留自动分类")
        elif plan["category_source"] == "issue":
            lines.append("自动分类依据不足，已采用申请人建议的分类，请复核。")
        elif hints["category"] == package["category_id"]:
            lines.append("建议分类与自动分类一致")
        else:
            lines.append("建议分类 " + clean(hints["category"]) + " 与自动分类不同，保留自动分类")
    if plan["origin"] == "issue":
        lines.append("采用申请简介 " + clean(package["description"]))
    elif "description" in hints and not hints["description"]:
        lines.append("建议简介无效，保留上游简介")
    else:
        lines.append("保留上游简介")
    if hints.get("icon"):
        lines.append("采用项目图标 " + clean(hints["icon"]) + "，发布时校验图片")
    elif "icon" in hints:
        lines.append("图标地址无效，发布时自动采集")
    return lines


def body(plan):
    s, p = plan["sample"], parse(plan["package"])
    lines = [f"[{clean(plan['name'])}](https://github.com/{plan['name']})",
             f"仓库 ID {plan['id']}，许可 {clean(s['license'])}",
             "原简介 " + clean(s.get("description", "")),
             "分类 " + clean(p["category_id"]) + " / " + plan["category_source"],
             *review_notes(plan, p),
             "## 附件验证", "模板 | 组 | 版本 | 目标 | 实际命中 | 漏选 | 多选", "---|---|---|---|---|---|---"]
    if "quality" in plan:
        quality = plan["quality"]
        lines[1:1] = [f"审核优先级 {quality['total']}/100，观察时间 {clean(quality['observed_at'])}",
                      "请核对签名、公证、依赖与权限，摘要仅用于文件比对。"]
    for row in plan["reviews"]:
        lines.append(" | ".join(clean(x) or "无" for x in [row["id"], row.get("group") or "未入选", row["tag"],
                     *[", ".join(row.get(k) or []) for k in ("target", "hits", "missing", "extra")]]))
    lines += ["", "未覆盖或排除 " + clean(", ".join(plan.get("uncovered", [])))[:1500],
              "请核对产品归属、平台、许可和模板。历史命中不能保证后续版本或软件安全。",
              "样本摘要 " + plan["evidence"]]
    if "issue" in plan:
        issue = int(plan["issue"])
        lines.insert(0, f"来自收录申请 #{issue}")
        lines.extend(["", f"Closes #{issue}"])
    text = "\n".join(lines)
    check(len(text) <= 60000)
    return text


def attestation(plan):
    proof = {k: plan[k] for k in ("id", "definition", "evidence", "origin", "class_proof")}
    if "issue" in plan:
        proof["issue"] = plan["issue"]
        if "issue_category" in plan:
            proof["issue_category"] = plan["issue_category"]
    return proof


def stamp(plan):
    return STAMP + encode(dict(attestation(plan), run=int(os.environ["GITHUB_RUN_ID"])))


def trusted_run(read, evidence, base):
    run = read("actions/runs/"+str(int(evidence["run"])))
    check(run["head_repository"]["id"] == int(SOURCE) and run["head_branch"] == "master"
          and run["head_sha"] == base and run["run_attempt"] == 1
          and (run["event"] != "workflow_dispatch" or run["actor"]["id"] == OWNER)
          and (run["path"] == ISSUE_WORKFLOW) == ("issue" in evidence)
          and ("issue_category" not in evidence or "issue" in evidence)
          and (run["path"], run["event"]) in (
              (ISSUE_WORKFLOW, "issues"),
              (ISSUE_WORKFLOW, "schedule"),
              (".github/workflows/discover.yml", "schedule"),
              (".github/workflows/test-submission.yml", "workflow_dispatch"))
          and 0 <= time.time()-epoch(run["created_at"]) <= MAX_AGE, "expired or unrelated evidence")


def verify_report(read, evidence, base, lock_hash):
    trusted_run(read, evidence, base)
    rid = int(evidence["run"])
    items = read(f"actions/runs/{rid}/artifacts?name=discovery-report")["artifacts"]
    check(len(items) == 1)
    item = items[0]
    check(item["name"] == "discovery-report" and not item["expired"] and
          item["workflow_run"]["id"] == rid and item["size_in_bytes"] <= MAX_REPORT+65536)
    report = unpack(read(f"actions/artifacts/{item['id']}/zip", raw=True), REPORT, MAX_REPORT)
    identity = report["identity"]
    plans = [p for p in report["plans"] if p["id"] == evidence["id"]]
    check(identity["repo"] == SOURCE and identity["run"] == rid and identity["attempt"] == 1
          and identity["base"] == base and identity["policy"] == digest(POLICY)
          and identity["tool"] == lock_hash and not report["counts"].get("incomplete")
          and [attestation(p) for p in plans] == [attestation(evidence)],
          "missing attested candidate")
    return plans[0]


def request(path, data, token, budget, *, method="POST"):
    budget.charge()
    env = dict(os.environ, GH_TOKEN=token)
    env.pop("APP_TOKEN", None)
    result = subprocess.run(["gh", "api", "-i", "--method", method, f"repos/{REPO}/{path}", "--input", "-"],
                            input=encode(data).encode(), env=env, capture_output=True, timeout=30)
    return budget.response(result)


def find_branch(api, base, branch, plan):
    # Ask for one exact ref. The REST prefix listing has a long polling interval.
    check(BOT.fullmatch(branch))
    sha = remote("refs/heads/"+branch)
    if not sha:
        return None
    check(re.fullmatch(SHA, sha))
    commit = api("commits/"+sha)
    line = commit["commit"]["message"].splitlines()[-1]
    check(line.startswith(STAMP), "unrecognized submission")
    evidence = parse(line[len(STAMP):])
    verify_report(api, evidence, base, digest(LOCK))
    check([p["sha"] for p in commit["parents"]] == [base] and
          attestation(evidence) == attestation(plan) and
          (commit["author"] or {}).get("id") == int(os.environ["BOT_ID"]) and
          len(commit["files"]) == 1 and commit["files"][0]["filename"] == plan["path"] and
          commit["files"][0]["status"] == "added", "existing branch conflict")
    b = api("git/blobs/"+commit["files"][0]["sha"])
    check(base64.b64decode(b["content"]) == plan["package"].encode(), "branch differs")
    return sha


def send(plan, base, catalog_sha, budget, history, token):
    api = budget.api
    rid = plan["id"]
    branch = PREFIX+rid
    check(BOT.fullmatch(branch) and re.fullmatch(PACKAGE, plan["path"]))
    check(hashlib.sha256(plan["package"].encode()).hexdigest() == plan["definition"])
    title = "收录 " + plan["name"]
    content = body(plan)
    policy = load()

    def confirmed():
        name = verify_issue([plan], budget) if "issue" in plan else plan["name"]
        return confirmed_repository(budget, name, rid, policy["discovery"])

    existing = find_branch(api, base, branch, plan)
    if existing:
        check(not any(p["branch"] == branch and p["head"] == existing for p in history["records"].values()),
              "old submission branch retained")
    else:
        if not confirmed():
            return None
        parent = api("git/commits/"+base)["tree"]["sha"]
        tree = request("git/trees", dict(base_tree=parent, tree=[dict(path=plan["path"],
                       mode="100644", type="blob", content=plan["package"])]), token, budget)
        commit = request("git/commits", dict(message=title+"\n\n"+stamp(plan),
                         tree=tree["sha"], parents=[base]), token, budget)
        require_baseline(base, remote(HEAD))
        require_baseline(catalog_sha, remote(CAT))
        if "issue" in plan:
            verify_issue([plan], budget)
        request("git/refs", dict(ref="refs/heads/"+branch, sha=commit["sha"]), token, budget)
        existing = commit["sha"]
    now = int(time.time())
    current = ledger(api, history["known"], history, int(os.environ["BOT_ID"]), now)
    enforce_active(policy, rid, current, now, issue="issue" in plan)
    check(find_branch(api, base, branch, plan) == existing, "head changed")
    check(not api(f"pulls?state=open&base=master&head=lifei6671:{branch}"), "PR already exists")
    if not confirmed():
        return None
    check(remote(HEAD) == base and remote(CAT) == catalog_sha)
    # Only production submissions enter review directly. Keep the restricted test run in draft.
    draft = os.environ["GITHUB_EVENT_NAME"] not in ("issues", "schedule")
    created = request("pulls", dict(base="master", head=branch, title=title, body=content, draft=draft), token, budget)
    check(created["user"]["id"] == int(os.environ["BOT_ID"]) and created["head"]["sha"] == existing)
    print("Submitted", created["number"], created["head"]["sha"])
    return created["number"], existing


def submit():
    guard()
    ticket = parse(TICKET.read_bytes())
    base = git("rev-parse", "HEAD")
    policy = load()
    check(ticket["identity"] == binding(base, parse(Path("catalog.source.json").read_bytes())))
    budget = Budget(ticket["remaining"], ticket["deadline"])
    with record_limit(WORK, ticket["identity"], budget):
        if issue_run():
            check(budget.left >= ISSUE_REQUESTS, "insufficient submission budget")
            verify_issue(ticket["plans"], budget)
        else:
            check(all("issue" not in p for p in ticket["plans"]))
        submitted = []
        for plan in ticket["plans"]:
            scope(policy, plan["id"])
            now = int(time.time())
            before = budget.left
            history = ledger(budget.api, ticket["history"]["known"], ticket["history"],
                             int(os.environ["BOT_ID"]), now)
            enforce_active(policy, plan["id"], history, now, issue="issue" in plan)
            if "issue" in plan:
                # Re-estimate the second scan if PR activity changed after prepare.
                check(budget.left >= ISSUE_REQUESTS - 2 + max(0, before - budget.left - 1),
                      "insufficient submission budget")
            created = send(plan, base, ticket["catalog_sha"], budget, history, os.environ["APP_TOKEN"])
            if created is None:
                if "issue" not in plan:
                    warn_deferred(plan, star_failure(policy["discovery"]))
                    continue
                with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as output:
                    print("result=stars", file=output)
                return
            number, head = created
            if "issue" in plan:
                check(re.fullmatch(SHA, head))
                with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as output:
                    print("pr="+str(int(number)), file=output)
                    print("head="+head, file=output)
            submitted.append(dict(id=plan["id"], number=number))
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as summary:
                print("Submitted", len(submitted), "repository", plan["id"], "PR", number, file=summary)


def validated(api, head, branch):
    """Only accept the independent package workflow's latest status on the submitted commit."""
    prefix = f"https://github.com/{REPO}/actions/runs/"
    for attempt in range(VALIDATION_POLLS):
        if attempt:
            time.sleep(VALIDATION_INTERVAL)
        statuses = api(f"commits/{head}/statuses")
        status = next((s for s in statuses if s["context"] == "registry/validated"), None)
        if not status or status["state"] == "pending":
            continue
        if status["state"] != "success" or status["creator"]["id"] != ACTIONS_BOT_ID:
            return False
        match = re.fullmatch(re.escape(prefix)+r"([0-9]+)", status.get("target_url") or "")
        if not match:
            return False
        run = api("actions/runs/"+match[1])
        if run["status"] == "completed":
            return (run["conclusion"] == "success" and run["event"] == "pull_request_target"
                    and run["path"] == ".github/workflows/validate.yml" and run["head_sha"] == head
                    and run["head_branch"] == branch and run["head_repository"]["id"] == int(SOURCE))
    return False


def merge_issue():
    guard()
    check(issue_run(), "only Issue submissions can merge")
    policy = load()
    ticket = parse(TICKET.read_bytes())
    plan, = ticket["plans"]
    scope(policy, plan["id"])
    base = os.environ["GITHUB_SHA"]
    check("issue" in plan and ticket["identity"] == binding(base, parse(Path("catalog.source.json").read_bytes())))
    number = int(os.environ["PR_NUMBER"])
    head = os.environ["PR_HEAD"]
    branch = PREFIX+plan["id"]
    check(number > 0 and re.fullmatch(SHA, head) and BOT.fullmatch(branch))
    budget = Budget()
    with record_limit(WORK, ticket["identity"], budget):
        if not validated(budget.api, head, branch):
            print("Independent check failed or timed out. Leaving PR for manual review.", number)
            return
        pr = budget.api(f"pulls/{number}")
        check(pr["state"] == "open" and pr["draft"] is False and not pr["locked"]
              and pr["user"]["id"] == int(os.environ["BOT_ID"]) and pr["user"]["type"] == "Bot"
              and pr["head"]["repo"]["id"] == int(SOURCE) and pr["head"]["ref"] == branch
              and pr["head"]["sha"] == head and pr["base"]["ref"] == "master" and pr["base"]["sha"] == base
              and pr["body"].replace("\r\n", "\n") == body(plan)
              and not any(label["name"] == "rejected" for label in pr["labels"]), "submission changed")
        name = verify_issue([plan], budget)
        if not confirmed_for_merge(budget, name, plan, policy["discovery"]):
            print("Repository no longer meets automatic inclusion criteria.", number)
            return
        check(remote(HEAD) == base and remote(CAT) == ticket["catalog_sha"], "submission baseline changed")
        result = request(f"pulls/{number}/merge", dict(sha=head, merge_method="merge"),
                         os.environ["APP_TOKEN"], budget, method="PUT")
        check(result["merged"] is True, "automatic merge refused")
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as output:
            print("result=merged", file=output)
        print("Merged Issue PR", number, result["sha"])


if __name__ == "__main__":
    if sys.argv[1] == "merge":
        merge_issue()
        sys.exit(0)
    try:
        if sys.argv[1] == "prepare":
            with tempfile.TemporaryDirectory() as root:
                prepare(Path(root))
        elif sys.argv[1] == "submit":
            submit()
    except (QuotaFull, BaselineChanged) as exc:
        if not issue_run():
            raise
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as output:
            result = "quota" if isinstance(exc, QuotaFull) else "baseline"
            print("result="+result, file=output)
