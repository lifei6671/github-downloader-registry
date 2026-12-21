"""Generate without write access. Publish only the checked bytes from this run."""
import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

from registry import (REPO, SOURCE, CAT, HEAD, LIMIT, LOCK, STATE_LIMIT, acquire, api,
                      blob, command, digest, fetch, git, remote, require, run_cli)

OUT = Path(os.environ.get("RUNNER_TEMP", ".")) / "publication"
WORKFLOW = ".github/workflows/publish.yml"
NAME = "rotation"
FILE = "catalog.json"
ICONS = "icons.json"
ICONS_LIMIT = 1 << 20
STATE = "state.json"
MAX_AGE = 14 * 86400
RUN_WINDOW = 12  # Include the seven extra schedule slots on small sources.
MAX_CHECKPOINTS = 5


def usable(run, current, now):
    return (run["run_number"] < current and run["run_attempt"] == 1 and run["path"] == WORKFLOW and
            run["head_repository"]["id"] == int(SOURCE) and run["head_branch"] == "master"
            and run["event"] in ("push", "workflow_dispatch", "schedule")
            and run["status"] == "completed" and run["conclusion"] in ("success", "failure")
            and 0 <= now - datetime.datetime.fromisoformat(run["created_at"].replace(
                "Z", "+00:00")).timestamp() <= MAX_AGE)


def state_bytes(raw, old, now, success):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        require(z.namelist() == [STATE] and z.getinfo(STATE).file_size <= STATE_LIMIT,
                "invalid checkpoint archive")
        data = z.read(STATE)
    state = json.loads(data)
    require(state["source_repo_id"] == SOURCE and state["catalog_id"] ==
            json.loads(Path("catalog.source.json").read_bytes())["catalog_id"]
            and state["schema_version"] == state["match_version"] == 1 and
            0 <= now - state["checked"] <= MAX_AGE and
            0 <= state["cooldown"] <= now + MAX_AGE and isinstance(state["entries"], list)
            and len(state["entries"]) <= 1000, "invalid checkpoint")
    # A failed push can leave a cooldown on a candidate that never became
    # public. Honor the API deadline but never import its cursor or cache.
    if state["cooldown"] > now:
        raise RuntimeError(f"upstream cooldown until {state['cooldown']}")
    require(success and old and state["snapshot_hash"] == hashlib.sha256(old.rstrip(b"\n")).hexdigest(),
            "uncommitted or unrelated checkpoint")
    return data


def restore(tmp, old):
    now, current = int(time.time()), int(os.environ["GITHUB_RUN_NUMBER"])
    # Artifact IDs and repository-wide listing order need not follow publication order.
    runs = api(f"actions/workflows/publish.yml/runs?branch=master&status=completed&per_page={RUN_WINDOW}")
    checked = 0
    for run in sorted(runs["workflow_runs"], key=lambda r: r["run_number"], reverse=True):
        if not usable(run, current, now):
            continue
        if checked == MAX_CHECKPOINTS:
            break
        time.sleep(1)
        files = api(f"actions/runs/{run['id']}/artifacts?name={NAME}")["artifacts"]
        if len(files) != 1:
            continue
        artifact = files[0]
        if (artifact["workflow_run"]["id"] != run["id"] or artifact["name"] != NAME or
                artifact["expired"] or artifact["size_in_bytes"] > STATE_LIMIT + 65536):
            continue
        checked += 1
        time.sleep(1)
        raw = command("gh", "api", f"repos/{REPO}/actions/artifacts/{artifact['id']}/zip")
        try:
            data = state_bytes(raw, old, now, run["conclusion"] == "success")
        except (ValueError, KeyError, TypeError, zipfile.BadZipFile):
            print("checkpoint rejected", artifact["id"])
            continue
        print("restored checkpoint", run["id"], artifact["id"])
        path = tmp / "previous.json"
        path.write_bytes(data)
        return path
    return None


def output(key, value):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as f:
        print(f"{key}={value}", file=f)


def rotation_due(schedule, count, state, now):
    # Only the daily slot may rebuild a small source without a checkpoint.
    # Other slots catch up if yesterday's late run shifted the 24-hour deadline.
    if schedule.split()[1] == "12" or count > 100:
        return True
    if state is None:
        return False
    entries = json.loads(state.read_bytes())["entries"]
    return any(item["next_due_at"] <= now for item in entries)


def previous_icons(prior):
    names = git("ls-tree", "--name-only", prior).splitlines()
    require(names in ([FILE], [FILE, ICONS]), "invalid publication tree")
    return blob(prior, ICONS, ICONS_LIMIT) if ICONS in names else None


def bind_icons(artwork, path):
    data = json.loads(path.read_bytes())
    snapshot = digest(path)
    if artwork is None:
        return json.dumps(dict(catalog_id=data["catalog_id"], snapshot_hash=snapshot,
                               icons=[])).encode()
    pack = json.loads(artwork)
    require(pack["catalog_id"] == data["catalog_id"], "wrong marketplace identity")
    if pack["snapshot_hash"] == snapshot:
        return artwork
    # Older locked tools cannot refresh artwork. Never transfer attachments to another release.
    repos = {p["id"]: p["repository"] for p in data["packages"]}
    releases = {d["package_id"]: d.get("release") for d in data["display"]}
    pack["icons"] = [i for i in pack["icons"] if i["repository"] in repos.values()]
    pack["apps"] = [a for a in pack.get("apps", [])
                    if repos.get(a["package_id"]) == a["repository"]
                    and releases.get(a["package_id"]) == a.get("release")]
    pack["snapshot_hash"] = snapshot
    return (json.dumps(pack, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def backfill_missing_apps(state, artwork, now):
    # Older publishers recorded successful polls without emitting app metadata.
    # Reuse the normal CLI request budget, validators and upstream backoff.
    if state is None:
        return
    apps = json.loads(artwork).get("apps", []) if artwork is not None else []
    known = {app["package_id"] for app in apps}
    progress = json.loads(state.read_bytes())
    missing = []
    for entry in progress["entries"]:
        if (entry["package_id"] not in known and not entry["failures"]
                and entry.get("poll_at", 0) <= now < entry["next_due_at"]):
            entry["next_due_at"] = now
            missing.append(entry["package_id"])
    if missing:
        print("backfill", missing)
        state.write_bytes(json.dumps(progress, ensure_ascii=False, separators=(",", ":")).encode())


def generate(tmp):
    require(os.environ["GITHUB_RUN_ATTEMPT"] == "1", "start a new dispatch instead of re-running")
    source = git("rev-parse", "HEAD")
    require(remote(HEAD) == source, "master has moved, use the newer run")
    init = os.environ.get("INITIALIZE") == "true"
    prior = remote(CAT)
    require(prior or (init and os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch" and
                      os.environ.get("INIT_COMMIT") == source), "missing publication baseline")
    if init:
        require(not prior, "catalog already initialized")
    old = b""
    artwork = None
    previous = previous_pack = "--init"
    if prior:
        fetch(CAT, prior)
        artwork = previous_icons(prior)
        if artwork is not None:
            previous_pack = tmp / "previous-icons.json"
            previous_pack.write_bytes(artwork)
        old = blob(prior, FILE, LIMIT)
        if artwork is not None:
            require(json.loads(artwork)["snapshot_hash"] == hashlib.sha256(old).hexdigest(),
                    "invalid prior snapshot")
        previous = tmp / "previous-catalog.json"
        previous.write_bytes(old)
    state = restore(tmp, old)
    if os.environ["GITHUB_EVENT_NAME"] == "schedule" and not rotation_due(
            os.environ["EVENT_SCHEDULE"], len(list(Path("packages").glob("*/*.json"))),
            state, int(time.time())):
        print("small source, no overdue packages")
        return
    lock = json.loads(LOCK.read_bytes())
    legacy = lock["version"] in ("0.4.3", "0.4.4", "0.4.5")
    if not legacy:
        backfill_missing_apps(state, artwork, int(time.time()))
    tool = acquire(tmp, lock)
    OUT.mkdir()
    try:
        report, delta = run_cli(tool, ".", previous, tmp, source, False, state)
        if legacy:
            # No icons command on these releases. Rebind only compatible artwork.
            (OUT / ICONS).write_bytes(bind_icons(artwork, tmp / FILE))
        else:
            env = os.environ.copy()
            for key in ("GITHUB_TOKEN", "GH_TOKEN"):
                env.pop(key, None)
            env["REGISTRY_MARKET_DATA"] = str(tmp / "market.json")
            result = command(tool, "icons", tmp / FILE, previous_pack, OUT / ICONS, env=env)
            print("icons", json.loads(result))
        shutil.copyfile(tmp / FILE, OUT / FILE)
        shutil.copyfile(tmp / STATE, OUT / STATE)
    except Exception:
        # A failed run never supplies new progress. Carry over only the
        # global cooldown on the old snapshot and its previously committed entries.
        pending = tmp / STATE
        if pending.exists():
            value = json.loads(pending.read_bytes())
            if value["cooldown"] > time.time():
                value["entries"] = []
                value["snapshot_hash"] = ""
                (OUT / STATE).write_text(json.dumps(value, separators=(",", ":")))
        raise
    manifest = dict(source=source, prior=prior, lock=digest(LOCK), changed=delta["changed"],
                    revision=report["revision"], sha256=report["sha256"],
                    icons_sha256=digest(OUT / ICONS),
                    run=os.environ["GITHUB_RUN_ID"], attempt=os.environ["GITHUB_RUN_ATTEMPT"])
    print(json.dumps(manifest))
    path = OUT / "manifest.json"
    path.write_text(json.dumps(manifest))
    output("manifest", digest(path))
    output("source", source)


def push(commit, prior, source):
    for attempt in range(2):
        tip = remote(CAT)
        if tip == commit:
            return
        require(tip == prior and remote(HEAD) == source, "stale publication, regenerate")
        try:
            git("push", "origin", f"{commit}:{CAT}")
        except subprocess.SubprocessError:
            print("push not acknowledged", attempt + 1)
        if remote(CAT) == commit:
            return
    raise RuntimeError("publication not confirmed")


def check_manifest():
    path = OUT / "manifest.json"
    require(digest(path) == os.environ["EXPECTED"], "manifest changed")
    m = json.loads(path.read_bytes())
    source, prior = m["source"], m["prior"]
    require(m["run"] == os.environ["GITHUB_RUN_ID"] and
            m["attempt"] == os.environ["GITHUB_RUN_ATTEMPT"] and
            source == git("rev-parse", "HEAD") == remote(HEAD) and
            m["lock"] == digest(LOCK) and prior == remote(CAT), "baseline changed")
    path = OUT / FILE
    require(path.stat().st_size <= LIMIT and digest(path) == m["sha256"], "bytes changed")
    data = path.read_bytes()
    c = json.loads(data)
    path = OUT / ICONS
    require(path.stat().st_size <= ICONS_LIMIT and digest(path) == m["icons_sha256"],
            "icon bytes changed")
    icons = path.read_bytes()
    pack = json.loads(icons)
    require(pack["catalog_id"] == c["catalog_id"] and pack["snapshot_hash"] == m["sha256"],
            "wrong icon snapshot")
    revision = 0
    parent = []
    if prior:
        fetch(CAT, prior)
        old = blob(prior, FILE, LIMIT)
        previous = json.loads(old)
        require(previous["catalog_id"] == c["catalog_id"], "identity changed")
        revision = previous["revision"]
        parent = [prior]
        if not m["changed"]:
            require(data == old, "unexpected publication")
            if previous_icons(prior) == icons:
                print("unchanged", prior, revision)
                return
    else:
        require(os.environ.get("INIT_COMMIT") == source, "initialization not authorized")
    require(c["revision"] == m["revision"] == revision + int(not prior or m["changed"]),
            "unexpected revision")
    return m, {FILE: data, ICONS: icons}, parent


def create(endpoint, **body):
    return json.loads(command("gh", "api", f"repos/{REPO}/git/{endpoint}", "--input", "-",
                              data=json.dumps(body, ensure_ascii=False).encode()))["sha"]


def stage():
    result = check_manifest()
    if result is None:
        return
    m, files, parents = result
    tree = create("trees", tree=[dict(path=name, mode="100644", type="blob", content=data.decode())
                                 for name, data in files.items()])
    commit = create("commits", tree=tree, parents=parents,
                    message=f"chore: publish revision {m['revision']} from {m['source']}")
    details = api(f"git/commits/{commit}")
    require([p["sha"] for p in details["parents"]] == parents and details["tree"]["sha"] == tree,
            "commit changed")
    entries = api(f"git/trees/{tree}")["tree"]
    require([entry["path"] for entry in entries] == sorted(files), "unexpected tree paths")
    for entry in entries:
        require(entry["type"] == "blob" and entry["mode"] == "100644" and
                entry["sha"] == git("hash-object", "--stdin", data=files[entry["path"]]),
                "invalid tree")
    output("commit", commit)
    output("prior", m["prior"])


def publish():
    commit, source = os.environ["PUBLISH_SHA"], os.environ["SOURCE_SHA"]
    require(source == git("rev-parse", "HEAD"), "wrong checkout")
    prior = os.environ["PRIOR_SHA"]
    fetch(commit, commit, depth=2)
    require(git("show", "-s", "--format=%P", commit) == prior, "wrong publication parent")
    push(commit, prior, source)
    print("published", commit, "from", source)


if __name__ == "__main__":
    require(os.environ["GITHUB_REPOSITORY"] == REPO and os.environ["GITHUB_REF"] == HEAD and
            os.environ["GITHUB_EVENT_NAME"] in ("push", "workflow_dispatch", "schedule"),
            "trusted branch required")
    if sys.argv[1:] == ["generate"]:
        with tempfile.TemporaryDirectory() as directory:
            generate(Path(directory))
    elif sys.argv[1:] == ["stage"]:
        stage()
    elif sys.argv[1:] == ["write"]:
        publish()
    else:
        raise ValueError("expected generate, stage or write")
