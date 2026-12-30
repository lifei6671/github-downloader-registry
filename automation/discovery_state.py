"""Recover only published checkpoints and rebuild PR decisions from GitHub."""
import base64
import io
import re
import subprocess
import time
import zipfile
from datetime import datetime

from candidates import DAY
from policy import parse, check
from registry import TRANSFER_PREFIX, REPO, SOURCE, STATE_LIMIT, PACKAGE, SHA, command

WORKFLOW = ".github/workflows/discover.yml"
ISSUE_WORKFLOW = ".github/workflows/issue-submission.yml"
TEST_WORKFLOW = ".github/workflows/test-submission.yml"
STATE = "discovery-state.json"
COOLDOWN = "discovery-cooldown.json"
COOLDOWN_LIMIT = 4096
REPORT = "discovery-report.json"
MAX_AGE = 14 * DAY
SYNC_DEPTH = 32
PREFIX = "bot/discover/"
REPAIR_PREFIX = "bot/repair/"
REPAIR_STAMP = "Repair-v1 "
STAMP = "Discovery-v1 "
OWNER = 3665700
PAGE_SIZE = 100
WINDOW = 12
RECORD_VERSION = 1


def epoch(iso):
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())


class Budget:
    def __init__(self, remaining=470, deadline=None):
        self.deadline = deadline or int(time.time()) + 900
        self.left = remaining
        self.started = time.monotonic()
        self.last = 0
        self.cooldown = 0

    def charge(self, requests=1):
        check(self.left >= requests and time.monotonic() - self.started < 780 and
              self.cooldown <= time.time() < self.deadline, "discovery budget reached")
        self.left -= requests
        time.sleep(max(0, self.last + 1 - time.monotonic()))
        self.last = time.monotonic()

    def api(self, path, raw=False):
        return self.get(f"repos/{REPO}/{path}", raw)

    def get(self, path, raw=False):
        self.charge()
        if raw:
            return command("gh", "api", path, timeout=30)
        return self.response(subprocess.run(["gh", "api", "-i", path], capture_output=True, timeout=30))

    def response(self, result):
        headers, _, body = result.stdout.replace(b"\r\n", b"\n").partition(b"\n\n")
        values = {}
        for line in headers.decode(errors="replace").splitlines():
            key, _, value = line.partition(":")
            if value.strip().isdecimal():
                values[key.lower()] = int(value)
        now = int(time.time())
        if "x-poll-interval" in values:
            self.cooldown = max(self.cooldown, now+values["x-poll-interval"])
        if values.get("x-ratelimit-remaining", 1)*5 <= values.get("x-ratelimit-limit", 0):
            self.cooldown = max(self.cooldown, values.get("x-ratelimit-reset", now+60))
        if result.returncode or "retry-after" in values:
            self.cooldown = max(self.cooldown, now+values.get("retry-after", 60))
        check(not result.returncode, "incomplete GitHub response")
        return parse(body)


def unpack(data, name, limit):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        check(z.namelist() == [name] and z.getinfo(name).file_size <= limit)
        with z.open(name) as f:
            body = f.read(limit + 1)
            check(len(body) <= limit)
            return parse(body)


def checkpoint(data, now, run, catalog_id, name=STATE):
    obj = unpack(data, name, COOLDOWN_LIMIT if name == COOLDOWN else STATE_LIMIT)
    check(obj["version"] == RECORD_VERSION and obj["repo"] == SOURCE and
          obj["catalog"] == catalog_id and obj["run"] == run["id"] and
          obj["base"] == run["head_sha"] and obj["attempt"] == run["run_attempt"] == 1 and
          0 <= now - obj["timestamp"] <= MAX_AGE and 0 <= obj["cooldown"] <= now+MAX_AGE)
    return obj


def cooldown_artifacts(api):
    page = 1
    while True:
        items = api(f"actions/artifacts?name=discovery-cooldown&per_page={PAGE_SIZE}&page={page}")["artifacts"]
        yield from items
        if len(items) < PAGE_SIZE:
            return
        page += 1


def submission_cooldown(api, identity, now):
    # A failed restore can record a shorter limit before it sees a prior one.
    until = 0
    allowed = {(ISSUE_WORKFLOW, "issues"), (ISSUE_WORKFLOW, "schedule"), (WORKFLOW, "schedule"), (TEST_WORKFLOW, "workflow_dispatch")}
    for item in cooldown_artifacts(api):
        ref = item.get("workflow_run") or {}
        if (item["expired"] or item["name"] != "discovery-cooldown"
                or item["size_in_bytes"] > COOLDOWN_LIMIT + 65536
                or ref.get("head_repository_id") != int(SOURCE) or ref.get("head_branch") != "master"):
            continue
        run = api(f"actions/runs/{ref['id']}")
        if (run["id"] != ref["id"] or (run["path"], run["event"]) not in allowed
                or run["run_attempt"] != 1 or run["status"] != "completed"
                or run["conclusion"] not in ("success", "failure")
                or (run["head_repository"] or {}).get("id") != int(SOURCE)
                or run["head_branch"] != "master" or not 0 <= now-epoch(run["created_at"]) <= MAX_AGE):
            continue
        data = api(f"actions/artifacts/{item['id']}/zip", raw=True)
        try:
            obj = checkpoint(data, now, run, identity["catalog"], COOLDOWN)
        except (ValueError, KeyError, TypeError, zipfile.BadZipFile):
            continue
        until = max(until, obj["cooldown"])
    return until


def restore(api, identity, now, current, include_test=False):
    result = dict(identity, queue=[], cursor=0, cooldown=submission_cooldown(api, identity, now))
    runs = []
    workflows = [WORKFLOW]
    if include_test:
        workflows.append(TEST_WORKFLOW)
    for path in workflows:
        name = path.split("/")[-1]
        query = f"actions/workflows/{name}/runs?branch=master&status=completed&per_page={WINDOW}"
        recent = api(query)["workflow_runs"]
        # Keep manual cooldowns without letting a burst of dry runs displace
        # the scheduled checkpoint. At most one extra page, on the same budget.
        if path == WORKFLOW and len(recent) == WINDOW and any(r["event"] == "workflow_dispatch" for r in recent):
            seen = {r["id"] for r in recent}
            scheduled = api(query + "&event=schedule")["workflow_runs"]
            recent = recent + [r for r in scheduled if r["event"] == "schedule" and r["id"] not in seen]
        for run in recent:
            if run["path"] != path:
                continue
            if path == WORKFLOW and run["run_number"] >= current:
                continue
            if path == TEST_WORKFLOW and run["event"] != "workflow_dispatch":
                continue
            runs.append(run)
    for run in sorted(runs, key=lambda r: (r["created_at"], r["id"]), reverse=True):
        if not (run["run_attempt"] == 1 and run["conclusion"] in ("success", "failure") and
                (run["head_repository"] or {}).get("id") == int(SOURCE) and
                run["head_branch"] == "master" and run["status"] == "completed" and
                run["event"] in ("workflow_dispatch", "schedule") and
                0 <= now-epoch(run["created_at"]) <= MAX_AGE):
            continue
        items = api(f"actions/runs/{run['id']}/artifacts?name=discovery-state")["artifacts"]
        if len(items) != 1:
            continue
        a = items[0]
        if (a["expired"] or a["name"] != "discovery-state" or a["size_in_bytes"] > STATE_LIMIT+65536
                or a["workflow_run"]["id"] != run["id"]):
            continue
        data = api(f"actions/artifacts/{a['id']}/zip", raw=True)
        try:
            obj = checkpoint(data, now, run, identity["catalog"])
        except (ValueError, KeyError, TypeError, zipfile.BadZipFile):
            continue
        result["cooldown"] = max(obj["cooldown"], result["cooldown"])
        # Manual and issue runs can extend cooldown, never advance the scheduled queue.
        if (run["path"] != WORKFLOW or run["event"] != "schedule" or run["conclusion"] != "success"
                or obj["policy"] != identity["policy"]):
            continue
        if obj["tool"] != identity["tool"]:
            # PR facts come from GitHub, independent of the CLI. Omit sync so ledger
            # lists every page and reuses only unchanged, closed PRs for the same bot.
            history = obj.get("history", {})
            if "history" not in result and history.get("complete"):
                result["history"] = dict(bot_id=history["bot_id"], records=history["records"], complete=False)
            continue
        for k in ("queue", "cursor", "history", "last_success", "cache", "evaluated"):
            if k in obj:
                result[k] = obj[k]
        break
    return result


def record(api, pr, bot_id):
    number = pr["number"]
    base, head = pr["base"], pr["head"]
    check(base["repo"]["id"] == int(SOURCE) and base["ref"] == "master")
    bot = bool(bot_id and pr["user"]["id"] == bot_id and pr["user"]["type"] == "Bot")
    branch = head["ref"]
    files = []
    for page in range(1, 31):
        rows = api(f"pulls/{number}/files?per_page=100&page={page}")
        files.extend(rows)
        if len(rows) < PAGE_SIZE:
            break
    check(len(files) == pr["changed_files"] and re.fullmatch(SHA, head["sha"]), "PR diff incomplete")
    ids, invalid = [], []
    for f in files:
        if f["status"] == "removed" or not re.fullmatch(PACKAGE, f["filename"]):
            continue
        if pr["merged_at"] and not bot and len(files) > 1:
            # Current definitions and the reviewed withdrawal list cover merged maintenance trees.
            continue
        blob = api("git/blobs/" + f["sha"])
        check(blob["encoding"] == "base64" and blob["size"] <= 256*1024)
        data = base64.b64decode(blob["content"])
        check(blob["sha"] == f["sha"] and len(data) == blob["size"])
        try:
            rid = parse(data)["repository"]["id"]
            check(re.fullmatch(r"[1-9][0-9]{0,18}", rid))
            ids.append(rid)
        except (KeyError, TypeError, ValueError):
            check(not bot and pr["state"] == "closed" and not pr["merged_at"], "unresolved submission")
            invalid.append(f["filename"])
    if bot:
        check(head["repo"]["id"] == int(SOURCE) and len(ids) == 1, "unexpected bot identity")
        if branch.startswith(TRANSFER_PREFIX):
            statuses = sorted(f["status"] for f in files)
            check(re.fullmatch(TRANSFER_PREFIX+ids[0]+r"-[a-f0-9]{16}", branch)
                  and statuses in (["renamed"], ["added", "removed"])
                  and all(re.fullmatch(PACKAGE, f["filename"]) for f in files), "unexpected transfer")
        else:
            check(len(files) == 1 and branch in (PREFIX+ids[0], REPAIR_PREFIX+ids[0]), "unexpected bot diff")
    fingerprint = ""
    if bot and branch.startswith(REPAIR_PREFIX):
        commit = api("commits/"+head["sha"])
        footer = commit["commit"]["message"].splitlines()[-1]
        check(commit["sha"] == head["sha"] and (commit["author"] or {}).get("id") == bot_id
              and footer.startswith(REPAIR_STAMP), "unverified repair decision")
        proof = parse(footer[len(REPAIR_STAMP):])
        fingerprint = proof["fingerprint"]
        check(proof["id"] == ids[0] and re.fullmatch(r"[a-f0-9]{64}", fingerprint))
    rejected = False
    if any(label["name"] == "rejected" for label in pr["labels"]):
        events = api(f"issues/{number}/events?per_page=100")
        check(len(events) < PAGE_SIZE, "label history incomplete")
        rejected = any(e["event"] == "labeled" and e["label"]["name"] == "rejected"
                       and e["actor"]["id"] == OWNER for e in events)
        check(rejected, "unconfirmed maintainer decision")
    return dict(fingerprint=fingerprint, ids=ids, invalid=invalid, number=number, bot=bot, author=pr["user"]["id"], branch=branch, base=base["sha"],
                head=head["sha"], paths=[x["filename"] for x in files],
                previous_paths=[x["previous_filename"] for x in files if "previous_filename" in x],
                blobs=[x["sha"] for x in files], created=epoch(pr["created_at"]),
                closed=epoch(pr["closed_at"]) if pr["closed_at"] else 0,
                open=pr["state"] == "open", merged=bool(pr["merged_at"]),
                rejected=rejected, updated=pr["updated_at"])


def submission_issue(api, item, bot_id):
    # Discovery and Issue PRs share a branch prefix. Use the bot's immutable
    # commit evidence, not the editable PR body or the current Issue state.
    sha = item["head"]
    for _ in range(SYNC_DEPTH):
        commit = api("commits/" + sha)
        check(commit["sha"] == sha, "submission commit changed")
        parents = commit["parents"]
        if len(parents) == 1:
            break
        check(len(parents) == 2, "unexpected submission parents")
        sha = parents[0]["sha"]
        check(re.fullmatch(SHA, sha), "invalid submission parent")
    else:
        raise ValueError("submission history too deep")
    footer = commit["commit"]["message"].splitlines()[-1]
    check((commit["author"] or {}).get("id") == bot_id and footer.startswith(STAMP),
          "unverified submission origin")
    if sha != item["head"]:
        files = commit["files"]
        check(len(files) == 1 and files[0]["status"] == "added"
              and [files[0]["filename"]] == item["paths"] and [files[0]["sha"]] == item["blobs"],
              "submission changed after master update")
    proof = parse(footer[len(STAMP):])
    check(proof["id"] == item["ids"][0], "submission repository changed")
    if "issue" in proof:
        check(type(proof["issue"]) is int and proof["issue"] > 0, "invalid submission issue")
        return proof["issue"]
    return None


def ledger(api, known, previous, bot_id, now):
    if previous.get("bot_id") != bot_id:
        previous.clear()
    records = previous.setdefault("records", {})
    cutoff = min(previous.get("sync", 0), now-now % DAY)-1
    previous.update(bot_id=bot_id, complete=False, known=sorted(known))
    seen = set()
    for page in range(1, 31):
        rows = api(f"pulls?state=all&base=master&sort=updated&direction=desc&per_page=100&page={page}")
        for item in rows:
            key = str(item["number"])
            check(key not in seen, "unstable PR pagination")
            seen.add(key)
            if (key in records and records[key]["updated"] == item["updated_at"] and
                    records[key]["head"] == item["head"]["sha"] and not records[key]["open"] and
                    item["state"] == "closed"):
                continue
            pr = api("pulls/"+key)
            check(pr["updated_at"] == item["updated_at"] and pr["head"]["sha"] == item["head"]["sha"])
            records[key] = record(api, pr, bot_id)
        if len(rows) < PAGE_SIZE or epoch(rows[-1]["updated_at"]) < cutoff:
            break
    else:
        raise ValueError("incomplete review history")
    for key, item in records.items():
        if item["open"] and key not in seen:
            item = records[key] = record(api, api("pulls/"+key), bot_id)
        if (item["bot"] and item["branch"].startswith(PREFIX)
                and item["created"] >= now-now % DAY and "issue" not in item):
            item["issue"] = submission_issue(api, item, bot_id)
    previous.update(complete=True, sync=now)
    return previous
