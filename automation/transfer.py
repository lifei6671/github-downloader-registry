"""Turn a verified repository move into a single, manually merged draft."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

from candidates import DAY, remaining
from discover import TEMP, save, snapshot
from discovery_state import Budget, PAGE_SIZE, PREFIX, epoch, record, submission_issue
from health import CONTROL, artifact, checker, trusted
from issue_submission import RAW, URL
from policy import check, load, parse
from registry import (TRANSFER_PREFIX, CAT, HEAD, LOCK, PACKAGE, REPO, SOURCE, acquire, blob, command,
                      copy_source, digest, fetch, git, remote)
from submit import request

TICKET = TEMP / "transfer-ticket.json"
WORKFLOW = ".github/workflows/transfer.yml"
# Independent of the read-only health job. No full replay of historic PRs.
MAX_REQUESTS = 60
RESERVE = 16


def filename(name):
    check(URL.fullmatch("https://github.com/"+name) and not name.endswith("/")
          and name.split("/")[1] not in (".", ".."), "invalid repository name")
    return "packages/"+name.lower()+".json"


def plan_for(original, canonical):
    repo = original["repository"]
    rid = repo["id"]
    old = repo["owner"]+"/"+repo["name"]
    source, target = filename(old), filename(canonical)
    check(re.fullmatch(r"[1-9][0-9]{0,18}", rid) and original["id"] == "github:"+rid
          and source != target and not Path(target).exists(), "invalid or occupied destination")
    owner, name = canonical.split("/")
    updated = dict(original, repository=dict(repo, owner=owner, name=name))
    icon = original.get("icon_url", "")
    for prefix in (RAW, "https://github.com/"):
        start = prefix+old+"/"
        if icon.lower().startswith(start.lower()):
            updated["icon_url"] = prefix+canonical+"/"+icon[len(start):]
            break
    key = hashlib.sha256((source+"\n"+target).encode()).hexdigest()[:16]
    return dict(id=rid, old=old, new=canonical, source=source, target=target,
                branch=TRANSFER_PREFIX+rid+"-"+key,
                content=json.dumps(updated, ensure_ascii=False, indent=2)+"\n")


def verified(plan, budget):
    # The old URL must still resolve to this repository, not a new occupant.
    for path in ("repos/"+plan["old"], "repos/"+plan["new"], "repositories/"+plan["id"]):
        repo = budget.get(path)
        if not (repo.get("private") is False and repo.get("visibility") == "public"
                and type(repo.get("id")) is int and str(repo["id"]) == plan["id"]
                and repo.get("full_name") == plan["new"]):
            return False
    return True


def materialize(tree, plan):
    copy_source(tree)
    (tree/plan["source"]).unlink()
    target = tree/plan["target"]
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(plan["content"].encode())


def check_diff(base, head, plan):
    changes = command("git", "diff-tree", "--no-commit-id", "-r", "--no-renames",
                      "--name-status", "-z", base, head).split(b"\0")
    expected = sorted([(b"D", plan["source"].encode()), (b"A", plan["target"].encode())])
    check(len(changes) == 5 and not changes[-1] and
          sorted(zip(changes[:4:2], changes[1:4:2])) == expected,
          "only the exact repository move is allowed")
    check(blob(head, plan["target"], 256 << 10) == plan["content"].encode(),
          "unexpected changes to transferred package")


def candidate(tree, pr, base, head, bot_id):
    # Reconstruct from the trusted base. Never trust the proposed path or PR body.
    ref = pr["head"]["ref"]
    match = re.fullmatch(TRANSFER_PREFIX+r"([1-9][0-9]{0,18})-[a-f0-9]{16}", ref)
    check(match and bot_id and pr["user"]["type"] == "Bot" and pr["user"]["id"] == bot_id
          and pr["head"]["repo"]["id"] == int(SOURCE), "untrusted transfer")
    rid = match[1]
    packages = (parse(path.read_bytes()) for path in Path("packages").glob("*/*.json"))
    original, = [p for p in packages if p["id"] == "github:"+rid]
    budget = Budget(MAX_REQUESTS)
    name = budget.get("repositories/"+rid)["full_name"]
    plan = plan_for(original, name)
    check(plan["branch"] == ref and verified(plan, budget), "repository identity changed")
    check_diff(base, head, plan)
    materialize(tree, plan)
    return original["id"], plan["target"]


def available(api, bot_id, now):
    # Only open PRs and bot submissions created today affect the shared limits.
    opened = api(f"pulls?base=master&state=open&per_page={PAGE_SIZE}")
    if len(opened) == PAGE_SIZE:
        return None
    records = {pr["number"]: record(api, api("pulls/"+str(pr["number"])), bot_id)
               for pr in opened}
    today = now-now % DAY
    recent = api(f"pulls?base=master&state=all&sort=created&direction=desc&per_page={PAGE_SIZE}")
    if len(recent) == PAGE_SIZE and epoch(recent[-1]["created_at"]) >= today:
        return None
    for pr in recent:
        if pr["user"]["id"] != bot_id or epoch(pr["created_at"]) < today:
            continue
        number = pr["number"]
        if number not in records:
            records[number] = record(api, api("pulls/"+str(number)), bot_id)
        item = records[number]
        if item["branch"].startswith(PREFIX):
            item["issue"] = submission_issue(api, item, bot_id)
    if remaining(load()["submission"], dict(complete=True, records=records), now):
        return [p for p in records.values() if p["open"]]
    return None


def blocked(plan, opened, api):
    paths = {plan["source"], plan["target"]}
    if any(plan["id"] in p["ids"] or paths.intersection(p["paths"]+p["previous_paths"])
           for p in opened):
        return True
    # A closed draft is a maintainer decision. A different move gets a different ref.
    return bool(api("pulls?state=all&base=master&head=lifei6671:"+plan["branch"]))


def existing_branch(plan, budget):
    ref = "refs/heads/"+plan["branch"]
    sha = remote(ref)
    if sha:
        commit = budget.api("commits/"+sha)
        check((commit["author"] or {}).get("id") == int(os.environ["BOT_ID"])
              and [x["sha"] for x in commit["parents"]] == [plan["base"]],
              "conflicting transfer branch")
        fetch(ref, sha, depth=2)
        check_diff(plan["base"], sha, plan)
    return sha


def publishing(budget):
    runs = budget.api("actions/workflows/publish.yml/runs?branch=master&per_page=5")
    return any(r["status"] != "completed" for r in runs["workflow_runs"])


def current(plan):
    return remote(HEAD) == plan["base"] and remote(CAT) == plan["catalog"]


def prepare(run, tmp, budget):
    now = int(time.time())
    check(trusted(run, now) and run["event"] == "schedule" and run["conclusion"] == "success",
          "expected successful scheduled health check")
    report = artifact(budget.api, run, "health-report")
    moves = [r for r in report["items"] if r["status"] == "unknown"
             and r.get("problem") == "moved" and r.get("canonical")]
    if not moves or report.get("truncated") or report["cooldown"] > now:
        return
    # Count the full health control allowance even when the scan used less.
    budget.left = min(budget.left, 500-CONTROL-report["requests"]-2)
    if budget.left < RESERVE+10:
        print("Defer transfer to preserve the scan budget")
        return
    base = os.environ["GITHUB_SHA"]
    if run["head_sha"] != base or remote(HEAD) != base or publishing(budget):
        print("Source changed or publishing, defer to the next scan")
        return
    sha, previous, catalog = snapshot(tmp, for_submission=True)
    if not (report["source_repo_id"] == SOURCE and report["checker_version"] == checker()
            and report["catalog_commit"] == sha and report["revision"] == catalog["revision"]
            and report["snapshot_hash"] == digest(previous)):
        print("Health snapshot changed, defer to the next scan")
        return
    packages = {p["id"]: p for p in catalog["packages"]}
    bot_id = int(os.environ["BOT_ID"])
    check(bot_id > 0)
    opened = available(budget.api, bot_id, now)
    if opened is None:
        print("No submission slots or incomplete PR history")
        return
    excluded = load()["discovery"]["excluded"]
    for row in moves:
        package = packages[row["package_id"]]
        if package["repository"]["id"] in excluded:
            continue
        path = row["path"]
        check(re.fullmatch(PACKAGE, path) and not Path(path).is_symlink())
        original = parse(Path(path).read_bytes())
        check({k: v for k, v in original.items() if k != "icon_url"} == package)
        try:
            plan = plan_for(original, row["canonical"])
        except ValueError as error:
            print("Skipping", row["package_id"], error)
            continue
        check(path == plan["source"])
        if blocked(plan, opened, budget.api) or not verified(plan, budget):
            continue
        plan.update(base=base, catalog=sha, run=run["id"])
        materialize(tmp/"source", plan)
        budget.charge(2)
        tool = acquire(tmp, parse(LOCK.read_bytes()))
        command(tool, "validate", tmp/"source")
        existing_branch(plan, budget)
        if budget.left < RESERVE or not current(plan) or budget.cooldown > time.time():
            print("Insufficient budget or stale transfer")
            return
        save(TICKET, dict(plan, remaining=budget.left, deadline=budget.deadline))
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as stream:
            print("ready=true", file=stream)
        return


def submit(plan, budget, token):
    branch = plan["branch"]
    query = "pulls?state=all&base=master&head=lifei6671:"+branch
    if publishing(budget) or not current(plan) or budget.api(query) or not verified(plan, budget):
        print("Transfer deferred after recheck")
        return
    sha = existing_branch(plan, budget)
    title = f"fix(registry): 迁移 {plan['old']} 至 {plan['new']}"
    if not sha:
        parent = budget.api("git/commits/"+plan["base"])["tree"]["sha"]
        changes = [dict(path=plan["source"], mode="100644", type="blob", sha=None),
                   dict(path=plan["target"], mode="100644", type="blob", content=plan["content"])]
        tree = request("git/trees", dict(base_tree=parent, tree=changes), token, budget)
        commit = request("git/commits", dict(message=title, tree=tree["sha"], parents=[plan["base"]]),
                         token, budget)
        check(current(plan), "source changed before branch creation")
        sha = commit["sha"]
        request("git/refs", dict(ref="refs/heads/"+branch, sha=sha), token, budget)
    if budget.api(query) or publishing(budget):
        return
    check(current(plan) and remote("refs/heads/"+branch) == sha, "transfer branch moved")
    body = (f"原地址 https://github.com/{plan['old']}\n\n新地址 https://github.com/{plan['new']}\n\n"
            f"GitHub 已确认两者均指向公开仓库 ID {plan['id']}。保留原软件包 ID 和附件规则。"
            f"请复核仓库、图标和最新附件后手动合并。\n\n"
            f"[健康检查记录](https://github.com/{REPO}/actions/runs/{plan['run']})")
    pr = request("pulls", dict(base="master", head=branch, title=title, body=body, draft=True),
                 token, budget)
    check(pr["user"]["id"] == int(os.environ["BOT_ID"]) and pr["head"]["sha"] == sha and pr["draft"])
    print("Submitted transfer for manual review", pr["number"], sha)


if __name__ == "__main__":
    check(os.environ["GITHUB_WORKFLOW_REF"] == REPO+"/"+WORKFLOW+"@"+HEAD
          and os.environ["GITHUB_REPOSITORY_ID"] == SOURCE and os.environ["GITHUB_REF"] == HEAD
          and os.environ["GITHUB_EVENT_NAME"] == "workflow_run" and os.environ["GITHUB_RUN_ATTEMPT"] == "1"
          and git("rev-parse", "HEAD") == os.environ["GITHUB_SHA"], "untrusted workflow")
    if sys.argv[1] == "prepare":
        with tempfile.TemporaryDirectory() as directory:
            prepare(parse(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())["workflow_run"],
                    Path(directory), Budget(MAX_REQUESTS))
    else:
        check(sys.argv[1] == "submit")
        ticket = parse(TICKET.read_bytes())
        submit(ticket, Budget(ticket["remaining"], ticket["deadline"]), os.environ["APP_TOKEN"])
