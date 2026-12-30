"""Trusted workflow glue. Only the pinned CLI reads and resolves definitions."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

TRANSFER_PREFIX = "bot/transfer/"
MAIN = "lifei6671/github-downloader"
REPO = MAIN + "-registry"
SOURCE = "1500376503"
LOCK = Path("automation/tool-version.json")
HEAD = "refs/heads/master"
CAT = "refs/heads/catalog"
SHA = r"[0-9a-f]{40}(?:[0-9a-f]{24})?"
PACKAGE = r"packages/[a-z0-9][a-z0-9-]*/[a-z0-9_.-]+\.json"
LIMIT = 8 << 20
STATE_LIMIT = 5 << 20
STATS_DATA = "repository-stats.json"
PLATFORM = "linux-amd64"


class CandidateDeferred(ValueError):
    """A known upstream failure confined to a single new package."""


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def command(*args, data=None, timeout=90, env=None):
    return subprocess.run(args, input=data, stdout=subprocess.PIPE, check=True,
                          timeout=timeout, env=env).stdout


def git(*args, **kw):
    return command("git", *args, **kw).decode().strip()


def api(path):
    return json.loads(command("gh", "api", "repos/" + REPO + "/" + path))


def remote(ref):
    rows = git("ls-remote", "--refs", "origin", ref).splitlines()
    if not rows:
        return ""
    sha, name = rows[0].split()
    require(len(rows) == 1 and name == ref and re.fullmatch(SHA, sha), "ambiguous ref")
    return sha


def fetch_tip(ref, depth=1):
    git("fetch", "--no-tags", f"--depth={depth}", "--no-recurse-submodules", "origin", ref)
    return git("rev-parse", "FETCH_HEAD^{commit}")


def fetch(ref, expected, depth=1):
    require(re.fullmatch(SHA, expected), "invalid commit")
    require(fetch_tip(ref, depth) == expected, "ref moved")


def tool_release(version):
    require(re.fullmatch(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}", version), "invalid tool version")
    # Only the original ten releases were distributed by the desktop repository.
    if re.fullmatch(r"0\.4\.([1-9]|10)", version):
        return MAIN, "v" + version
    return REPO, "registry-v" + version


def tool_files(version):
    return {platform: f"github-downloader-registry-{version}-{platform}" + suffix
            for platform, suffix in ((PLATFORM, ""), ("windows-amd64", ".exe"), ("darwin-universal", ""))}


def supported_protocol(header):
    schema, match = header.get("schema_version"), header.get("match_version")
    return type(schema) is int and type(match) is int and schema == match == 1


def verify_lock(lock):
    version = lock["version"]
    require((lock["repository"], lock["tag"]) == tool_release(version) and lock["source"] == "release" and
            re.fullmatch(SHA, lock["commit"]) and
            supported_protocol(lock), "invalid lock")
    names = tool_files(version)
    require(set(lock["artifacts"]) == names.keys(), "incomplete tool matrix")
    for platform, artifact in lock["artifacts"].items():
        name = names[platform]
        require(artifact["name"] == name and re.fullmatch("[a-f0-9]{64}", artifact["sha256"]),
                "invalid attachment")


def acquire(directory, lock):
    verify_lock(lock)
    asset = lock["artifacts"][PLATFORM]
    tool = directory / asset["name"]
    if not tool.exists():
        command("gh", "release", "download", lock["tag"], "--repo", lock["repository"],
                "--pattern", asset["name"], "--dir", directory)
    require(not tool.is_symlink() and digest(tool) == asset["sha256"], "tool SHA-256 mismatch")
    tool.chmod(0o700)
    version = json.loads(command(tool, "version"))
    require(version["platform"] == PLATFORM and all(version[k] == lock[k] for k in
            ("version", "commit", "schema_version", "match_version")), "incompatible binary")
    print(json.dumps(version), asset["sha256"], flush=True)
    return tool


def blob(rev, name, maximum):
    obj = f"{rev}:{name}"
    require(git("ls-tree", rev, "--", name).startswith("100644 blob "), "expected regular file")
    require(int(git("cat-file", "-s", obj)) <= maximum, "oversized blob")
    return command("git", "cat-file", "blob", obj)


def copy_source(path):
    # Only trusted base artwork is available to single-file submissions.
    path.mkdir()
    shutil.copyfile("catalog.source.json", path / "catalog.source.json")
    shutil.copytree("packages", path / "packages", symlinks=True)
    if Path("icons").is_dir():
        shutil.copytree("icons", path / "icons", symlinks=True)


def candidate(path, base, head):
    # Local tree diff covers every path, independent of REST pagination.
    changed = command("git", "diff-tree", "--no-commit-id", "-r", "--no-renames",
                      "--name-only", "-z", base, head).split(b"\0")
    require(len(changed) == 2 and not changed[-1], "expected exactly one changed file")
    name = changed[0].decode("ascii")
    require(re.fullmatch(PACKAGE, name), "only one package definition may change")
    content = blob(head, name, 256 << 10)
    copy_source(path)
    target = path / name
    require(target.resolve().is_relative_to(path.resolve()) and not target.is_symlink(), "invalid path")
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(content)
    print("checking", name, base, head)
    return json.loads(content)["id"], name


def current_pr(pr):
    transfer = pr["head"].get("ref", "").startswith(TRANSFER_PREFIX)
    live = api(f"pulls/{int(pr['number'])}")
    base, head = pr["base"]["sha"], pr["head"]["sha"]
    require(live["state"] == "open" and live["head"]["sha"] == head and
            live["base"]["sha"] == base and live["base"]["ref"] == "master" and
            live["changed_files"] in ((1, 2) if transfer else (1,)) and remote(HEAD) == base, "outdated or incomplete PR")
    return base, head


def run_cli(tool, tree, previous, directory, source, checking, state, budget=None, candidate_id=None):
    env = os.environ.copy()
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    rows, output = directory / "rows.json", directory / "catalog.json"
    env.update(REGISTRY_SOURCE_ID=SOURCE, REGISTRY_COMMIT=source,
               REGISTRY_UPDATED_AT=now, REGISTRY_NEXT_STATE=str(directory / "state.json"))
    if not checking:
        env["REGISTRY_MARKET_DATA"] = str(directory / "market.json")
        env["REGISTRY_STATS_DATA"] = str(directory / STATS_DATA)
    if state:
        env["REGISTRY_STATE"] = str(state)

    def cli(*args):
        timeout = 800
        if budget:
            timeout = min(timeout, int(budget.deadline - time.time()))
            require(timeout > 0, "deadline reached")
            if args[0] == "resolve":
                budget.charge(0)
                require(budget.left > 0, "request budget exhausted")
                env["REGISTRY_REQUEST_LIMIT"] = str(budget.left)
        data = json.loads(command(tool, *args, timeout=timeout, env=env))
        print(args[0], json.dumps(data, ensure_ascii=True), flush=True)
        return data

    cli("validate", tree)
    if previous != "--init":
        cli("validate", previous)
    try:
        summary = cli("resolve", tree, previous, "--changes" if checking else "--rotate", rows)
    finally:
        state_file = directory / "state.json"
        if budget and state_file.is_file():
            progress = json.loads(state_file.read_bytes())
            budget.cooldown = max(budget.cooldown, progress.get("cooldown", 0))
            budget.last = time.monotonic()
    if budget:
        budget.left -= summary["requests"]
        require(budget.left >= 0, "request budget exhausted")
    require(summary["source_commit"] == source, "resolution commit mismatch")
    if summary.get("pending"):
        require(not checking and previous != "--init" and 0 < summary["pending"] < summary["packages"],
                "unexpected partial resolution")
        return summary, None
    if checking:
        require(not summary["identity_changed"], "upstream identity changed")
        if candidate_id and summary["retry"] == [candidate_id]:
            raise CandidateDeferred("upstream read incomplete during trial build")
        require(not summary["retry"], "upstream not confirmed")
    if previous == "--init":
        require(not summary["identity_changed"] and not summary["retry"], "incomplete initialization")
    report = cli("build", tree, previous, rows, now, output)
    require(report["sha256"] == digest(output), "candidate checksum mismatch")
    cli("validate", output)
    delta = cli("diff", previous, output)
    return report, delta


def icon_only_change(before, after):
    return (after.get("icon_url") != "" and
            before.get("icon_url") != after.get("icon_url") and
            {k: v for k, v in before.items() if k != "icon_url"} ==
            {k: v for k, v in after.items() if k != "icon_url"})


def review_baseline(tool, published, tmp):
    """Replay trusted master offline. Only unchanged packages inherit published displays."""
    old = json.loads(published.read_bytes())
    observations = []
    for path in Path("packages").glob("*/*.json"):
        package = json.loads(path.read_bytes())
        # No upstream observation here. The CLI retains matching displays and
        # marks unpublished definitions unavailable in this temporary file.
        observations.append(dict(package_id=package["id"], repository=package["repository"],
                                 policy=package["release"], observed_at=old["updated_at"],
                                 status="unavailable", issue="retry", complete=False, assets=[]))
    facts, rows, baseline = tmp / "base-facts.json", tmp / "base-rows.json", tmp / "base.json"
    facts.write_bytes(json.dumps(dict(catalog_id=old["catalog_id"], observations=observations)).encode())
    command(tool, "resolve", ".", published, facts, rows)
    command(tool, "build", ".", published, rows, old["updated_at"], baseline)
    return baseline


def validate_pr(tmp):
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    pr = event["pull_request"]
    base, head = current_pr(pr)
    require(git("rev-parse", "HEAD") == base, "wrong trusted checkout")
    fetch(f"refs/pull/{int(pr['number'])}/head", head, depth=2)
    tree = tmp / "source"
    branch = pr["head"]["ref"]
    bot_id = int(os.environ.get("BOT_ID") or 0)
    transfer = branch.startswith(TRANSFER_PREFIX)
    if transfer:
        from transfer import candidate as transfer_candidate
        package, name = transfer_candidate(tree, pr, base, head, bot_id)
    else:
        package, name = candidate(tree, base, head)
    old = tmp / "old.json"
    prior = fetch_tip(CAT)
    old.write_bytes(blob(prior, "catalog.json", LIMIT))
    tool = acquire(tmp, json.loads(LOCK.read_bytes()))
    repair = branch.startswith("bot/repair/")
    if repair:
        from repair import validate_repair
        validate_repair(pr, package, base, head, tree, tool, bot_id)
    elif not transfer and (branch.startswith("bot/discover/") or bot_id and pr["user"]["id"] == bot_id):
        from submit import validate_bot
        validate_bot(pr, package, base, head, tree, tool, bot_id)
    # Repairs are bound to a specific published incident. Other PRs are
    # reviewed against their exact master commit, even during publication.
    baseline = old if repair else review_baseline(tool, old, tmp)
    _, delta = run_cli(tool, tree, baseline, tmp, head, True, None)
    # The strict v1 snapshot deliberately excludes publisher-only icon URLs.
    if not delta["changed"]:
        require(icon_only_change(json.loads(blob(base, name, 256 << 10)),
                                 json.loads((tree / name).read_bytes())), "no icon change")
    else:
        require(not delta["source_changed"] and delta["definitions"] == [package]
                and not delta["removed"], "not one package")
    catalog = json.loads((tmp / "catalog.json").read_bytes())
    row = next(item for item in catalog["display"] if item["package_id"] == package)
    print("official preview", json.dumps(row, ensure_ascii=True)[:8192])
    current_pr(pr)
    if repair:
        require(remote(CAT) == prior, "publication changed, rerun validation")


if __name__ == "__main__":
    require(os.environ["GITHUB_REPOSITORY"] == REPO, "unexpected repository")
    with tempfile.TemporaryDirectory() as directory:
        validate_pr(Path(directory))
