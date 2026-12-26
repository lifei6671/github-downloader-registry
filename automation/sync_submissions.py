"""Bring open discovery and Issue submissions up to date after a master push."""
import json
import os
import re
import subprocess

from discovery_state import SYNC_DEPTH
from registry import HEAD, PACKAGE, REPO, SHA, SOURCE, api, command, require
from submit import BOT


def eligible(pr, bot_id):
    head, base = pr["head"], pr["base"]
    return (pr["state"] == "open" and not pr["draft"] and not pr["locked"]
            and not any(label["name"] == "rejected" for label in pr["labels"])
            and pr["user"]["type"] == "Bot" and pr["user"]["id"] == bot_id
            and base["ref"] == "master" and base["repo"]["id"] == int(SOURCE)
            and (head["repo"] or {}).get("id") == int(SOURCE)
            and BOT.fullmatch(head["ref"]) is not None and re.fullmatch(SHA, head["sha"]) is not None)


def sync_one(pr, master, bot_id):
    number, head = int(pr["number"]), pr["head"]["sha"]
    # The PR's cached base SHA can lag behind the actual master ref.
    diff = api(f"compare/{master}...{head}?per_page=1")
    if not diff["behind_by"]:
        return
    files = diff["files"]
    # Leave room for both the new merge and the original submission's parent
    # in the trusted check's shallow fetch.
    if (not 0 < diff["ahead_by"] < SYNC_DEPTH - 1 or len(files) != 1
            or files[0]["status"] != "added" or not re.fullmatch(PACKAGE, files[0]["filename"])):
        print(f"::warning::PR #{number} needs manual review of its history or changed files")
        return
    live = api(f"pulls/{number}")
    if not eligible(live, bot_id) or live["head"]["sha"] != head or live["head"]["ref"] != pr["head"]["ref"]:
        print(f"PR #{number} changed during review, skipping")
        return
    if live["mergeable"] is False:
        print(f"::warning::PR #{number} has a merge conflict")
        return
    if api("git/ref/heads/master")["object"]["sha"] != master:
        print(f"PR #{number} deferred to the newer master push")
        return
    command("gh", "api", "--method", "PUT", f"repos/{REPO}/pulls/{number}/update-branch",
            "-f", f"expected_head_sha={head}", timeout=30)
    print(f"Requested update for PR #{number} at {head}", flush=True)


def sync(master, bot_id):
    require(bot_id > 0 and re.fullmatch(SHA, master), "invalid sync configuration")
    pages = json.loads(command("gh", "api", "--paginate", "--slurp",
                               f"repos/{REPO}/pulls?state=open&base=master&per_page=100"))
    failed = []
    for page in pages:
        for pr in page:
            if not eligible(pr, bot_id):
                continue
            try:
                sync_one(pr, master, bot_id)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                print(f"::error::Cannot update PR #{pr['number']}: {exc}")
                failed.append(pr["number"])
    require(not failed, f"Failed to sync PRs {failed}")


if __name__ == "__main__":
    require(os.environ["GITHUB_REPOSITORY_ID"] == SOURCE and os.environ["GITHUB_REF"] == HEAD
            and os.environ["GITHUB_EVENT_NAME"] == "push", "expected a master push")
    sync(os.environ["GITHUB_SHA"], int(os.environ["BOT_ID"]))
