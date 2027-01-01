"""Generate without write access. Publish only the checked bytes from this run."""
import base64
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

import listings
import relay_publication
import relay_catalog
import stats
from policy import parse
from registry import (REPO, SOURCE, CAT, HEAD, LIMIT, LOCK, STATE_LIMIT, STATS_DATA, acquire, api,
                      blob, command, digest, fetch, git, remote, require, run_cli, supported_protocol)

OUT = Path(os.environ.get("RUNNER_TEMP", ".")) / "publication"
WORKFLOW = ".github/workflows/publish.yml"
NAME = "rotation"
FILE = "catalog.json"
CATALOG_INDEX = "catalog-index.json"
CATALOG_INDEX_VERSION = 1
INDEX_MARKER = "catalog-index.sha256-"
ICONS = "icons.json"
ICON_INDEX = "icons-index.json"
ICON_VERSION = 1
PART_BYTES = 1 << 20
MAX_PARTS = 64
ICONS_LIMIT = MAX_PARTS * PART_BYTES
STATE = "state.json"
MAX_AGE = 14 * 86400
RUN_WINDOW = 12  # Include the seven extra schedule slots on small sources.
MAX_CHECKPOINTS = 5
FIRST_TOPICS_CLI = (0, 4, 16)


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
            and supported_protocol(state) and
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
    return any(item["next_due_at"] <= now or "staged" in item for item in entries)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def compact(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


def legacy_icons(pack):
    # Old readers reject unknown fields. Keep this view independent from the
    # lossless snapshot used by the next publication and shard-aware readers.
    view = dict(catalog_id=pack["catalog_id"], snapshot_hash=pack["snapshot_hash"], icons=[], apps=[])
    left = PART_BYTES - len(compact(view))
    retained = []
    for app in pack.get("apps", []):
        summary = {k: v for k, v in app.items() if k != "assets"}
        cost = len(compact(summary)) + 1
        if cost <= left:
            view["apps"].append(summary)
            retained.append(app)
            left -= cost
    for icon in pack["icons"]:
        cost = len(compact(icon)) + 1
        if cost <= left:
            view["icons"].append(icon)
            left -= cost
    for original, summary in zip(retained, view["apps"]):
        if original.get("assets"):
            cost = len(compact(original)) - len(compact(summary))
            if cost <= left:
                summary["assets"] = original["assets"]
                left -= cost
    return compact(view)


def icon_files(data):
    require(len(data) <= ICONS_LIMIT, "icon bundle exceeds publication budget")
    if len(data) <= PART_BYTES:
        return {ICONS: data}
    pack = json.loads(data)
    files = {ICONS: legacy_icons(pack)}
    parts = []
    for pos in range(0, len(data), PART_BYTES):
        part = data[pos:pos+PART_BYTES]
        files[f"icons-{len(parts)}.part"] = part
        parts.append(sha(part))
    files[ICON_INDEX] = compact(dict(version=ICON_VERSION, catalog_id=pack["catalog_id"],
                                    snapshot_hash=pack["snapshot_hash"], size=len(data),
                                    sha256=sha(data), parts=parts))
    return files


def catalog_index(catalog_id, snapshot_hash, data, files=None):
    # Fixed keys only. Readers never take a URL or a path from the index.
    extensions = dict(stats=dict(version=stats.VERSION, size=len(data), sha256=sha(data)))
    for key, name in (("icons_index", ICON_INDEX), ("icons", ICONS), ("listings", listings.FILE)):
        if files and name in files:
            content = files[name]
            require(0 < len(content) <= PART_BYTES, "invalid metadata size")
            extensions[key] = dict(version=1, size=len(content), sha256=sha(content))
    index = dict(version=CATALOG_INDEX_VERSION, catalog_id=catalog_id, snapshot_hash=snapshot_hash,
                 extensions=extensions)
    data = compact(index)
    require(len(data) <= PART_BYTES, "catalog index exceeds publication budget")
    return data


def previous_stats(prior, old):
    if not prior or git("ls-tree", "--name-only", prior, "--", stats.FILE) != stats.FILE:
        return {}
    raw = blob(prior, stats.FILE, stats.MAX_BYTES)
    index = parse(blob(prior, CATALOG_INDEX, PART_BYTES))
    catalog = parse(old)
    require(index["catalog_id"] == catalog["catalog_id"] and index["snapshot_hash"] == sha(old)
            and index["version"] == CATALOG_INDEX_VERSION, "wrong prior catalog index")
    extension = index["extensions"]["stats"]
    require(extension["version"] == stats.VERSION and extension["size"] == len(raw)
            and extension["sha256"] == sha(raw), "invalid prior statistics")
    return stats.decode(raw, catalog, index["snapshot_hash"])


def previous_icons(prior):
    names = git("ls-tree", "--name-only", prior).splitlines()
    markers = [name for name in names if name.startswith(INDEX_MARKER)]
    if markers:
        require(CATALOG_INDEX in names and markers == [INDEX_MARKER + sha(blob(prior, CATALOG_INDEX, PART_BYTES))],
                "invalid catalog index marker")
        names.remove(markers[0])
    for optional in (listings.FILE, CATALOG_INDEX, stats.FILE, relay_catalog.FILE):
        if optional in names:
            names.remove(optional)
    if ICON_INDEX not in names:
        require(names in ([FILE], [FILE, ICONS]), "invalid publication tree")
        return blob(prior, ICONS, PART_BYTES) if ICONS in names else None
    index = json.loads(blob(prior, ICON_INDEX, PART_BYTES))
    size = index["size"]
    require(index["version"] == ICON_VERSION and type(size) is int and PART_BYTES < size <= ICONS_LIMIT
            and isinstance(index["parts"], list) and len(index["parts"]) == (size-1)//PART_BYTES + 1,
            "invalid icon index")
    paths = [f"icons-{n}.part" for n in range(len(index["parts"]))]
    require(names == sorted([FILE, ICONS, ICON_INDEX, *paths]), "invalid publication tree")
    data = bytearray()
    for path, expected in zip(paths, index["parts"]):
        part = blob(prior, path, PART_BYTES)
        require(len(part) == min(PART_BYTES, size-len(data)) and sha(part) == expected, "invalid icon part")
        data.extend(part)
    require(sha(data) == index["sha256"], "invalid icon bundle")
    pack = json.loads(data)
    require(pack["catalog_id"] == index["catalog_id"] and pack["snapshot_hash"] == index["snapshot_hash"],
            "wrong icon index binding")
    return bytes(data)


def backfill_missing_apps(state, artwork, now, version, previous):
    # Reuse the normal CLI request budget, validators and upstream backoff.
    if state is None:
        return
    apps = json.loads(artwork).get("apps", []) if artwork is not None else []
    known = {app["package_id"] for app in apps}
    # The old CLI only supplied stars and language. Queue the first Topics
    # scan once. Unprocessed entries stay due in the normal rotation state.
    # Even an empty Topics array proves the new projection is already active.
    if (tuple(map(int, version.split("."))) >= FIRST_TOPICS_CLI and previous
            and not any("topics" in row for row in previous.values())):
        known.difference_update(previous)
    progress = json.loads(state.read_bytes())
    missing = []
    for entry in progress["entries"]:
        if ("staged" not in entry and entry["package_id"] not in known and not entry["failures"]
                and entry.get("poll_at", 0) <= now < entry["next_due_at"]):
            entry["next_due_at"] = now
            missing.append(entry["package_id"])
    if missing:
        print("backfill", len(missing))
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
    previous_rows = previous_stats(prior, old)
    backfill_missing_apps(state, artwork, int(time.time()), lock["version"], previous_rows)
    tool = acquire(tmp, lock)
    OUT.mkdir()
    try:
        report, delta = run_cli(tool, ".", previous, tmp, source, False, state)
        if report.get("pending"):
            # Persist progress only. Without a manifest the write jobs stay skipped.
            checkpoint = (tmp / STATE).read_bytes()
            progress = json.loads(checkpoint)
            require(progress["source_commit"] == source and progress["pending"] == report["pending"]
                    and progress["snapshot_hash"] == sha(old.rstrip(b"\n")) and len(checkpoint) <= STATE_LIMIT,
                    "inconsistent partial rotation")
            (OUT / STATE).write_bytes(checkpoint)
            print("Deferred catalog publication, remaining packages:", report["pending"])
            return
        env = os.environ.copy()
        for key in ("GITHUB_TOKEN", "GH_TOKEN"):
            env.pop(key, None)
        env["REGISTRY_MARKET_DATA"] = str(tmp / "market.json")
        env["REGISTRY_ICON_SOURCE"] = str(Path.cwd())
        env["REGISTRY_STATE"] = str(tmp / STATE)
        icon_state = tmp / "icon-state.json"
        env["REGISTRY_NEXT_STATE"] = str(icon_state)
        result = command(tool, "icons", tmp / FILE, previous_pack, OUT / ICONS, env=env)
        print("icons", json.loads(result))
        shutil.copyfile(tmp / FILE, OUT / FILE)
        observations = tmp / STATS_DATA
        updates = parse(observations.read_bytes()) if observations.is_file() else None
        (OUT / stats.FILE).write_bytes(stats.publication((OUT / FILE).read_bytes(), previous_rows,
                                                       updates, parse((OUT / ICONS).read_bytes())))
        checkpoint = icon_state.read_bytes()
        progress = json.loads(checkpoint)
        require(progress["source_commit"] == source and len(checkpoint) <= STATE_LIMIT
                and progress["snapshot_hash"] == sha((tmp / FILE).read_bytes().rstrip(b"\n")),
                "inconsistent icon rotation")
        (OUT / STATE).write_bytes(checkpoint)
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
                    icons_sha256=digest(OUT / ICONS), stats_sha256=digest(OUT / stats.FILE),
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


def relay_only():
    """No successful rotation. Reuse exactly the already published marketplace bytes."""
    source = git("rev-parse", "HEAD")
    prior = remote(CAT)
    require(prior and source == remote(HEAD), "missing trusted marketplace baseline")
    fetch(CAT, prior)
    result = relay_files(prior)
    if result is None:
        print("No independent relay change")
        return
    files, revision = result
    OUT.mkdir(exist_ok=True)
    manifest = dict(source=source, prior=prior, lock=digest(LOCK), relay_only=True,
                    index=sha(files[CATALOG_INDEX]), revision=revision,
                    run=os.environ["GITHUB_RUN_ID"], attempt=os.environ["GITHUB_RUN_ATTEMPT"])
    path = OUT / "manifest.json"
    path.write_bytes(compact(manifest))
    output("manifest", digest(path))
    output("source", source)


def rebuild_marketplace(prior):
    """Explicitly replace a published but unconfirmed child of the last signed catalog."""
    import catalog_head
    import relay_store
    require(os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and
            os.environ["CATALOG_REBUILD_TIP"] == prior, "approve the exact unconfirmed tip")
    _, archive = relay_store.load(relay_store.ARCHIVE)
    confirmed = archive["confirmed"]
    require("pending" not in archive and confirmed["head"] == remote(catalog_head.BRANCH),
            "resolve pending signature before rebuilding")
    signed = catalog_head.verify(confirmed["signed"].encode())
    fetch(CAT, prior, depth=2)
    previous = signed["commit"]
    require(git("show", "-s", "--format=%P", prior) == previous, "unexpected catalog ancestry")
    trusted, _ = relay_publication.read_tip(previous)
    require(sha(compact(trusted)) == signed["index_sha256"], "unverified baseline")
    relay_publication.verify_market_files(previous, trusted)
    published, _ = relay_publication.read_tip(prior)
    old = blob(previous, FILE, LIMIT)
    catalog = parse(old)
    current = parse(blob(prior, FILE, LIMIT))
    require(supported_protocol(catalog) and catalog["revision"] + 1 == current["revision"]
            and current["catalog_id"] == catalog["catalog_id"] and current["revision"] < 2**31-1,
            "unconfirmed revision bound")
    authority = trusted["extensions"].get("relay_revocations")
    if authority:
        latest = published["extensions"]["relay_revocations"]
        require(latest["revision"] >= authority["revision"]
                and set(latest["disabled"]) >= set(authority["disabled"]), "lost retirement history")
    catalog["revision"] = current["revision"] + 1
    data = compact(catalog)
    require(len(data) <= LIMIT, "rebuilt marketplace too large")
    pack = parse(previous_icons(previous))
    require(pack["snapshot_hash"] == sha(old), "wrong icon baseline")
    pack["snapshot_hash"] = sha(data)
    history = listings.publication(data, previous, old, blob(previous, listings.FILE, listings.MAX_BYTES))
    observations = stats.publication(data, previous_stats(previous, old), {}, pack)
    files = {FILE: data, listings.FILE: history, stats.FILE: observations, **icon_files(compact(pack))}
    index = catalog_index(catalog["catalog_id"], sha(data), observations, files)
    index = relay_publication.apply(prior, index, files)
    files.update({CATALOG_INDEX: index, INDEX_MARKER + sha(index): b""})
    return files, catalog["revision"]


def relay_files(prior):
    if os.getenv("CATALOG_REBUILD_TIP"):
        return rebuild_marketplace(prior)
    previous_icons(prior)
    root, _ = relay_publication.read_tip(prior)
    relay_publication.verify_market_files(prior, root)
    relay_publication.verify_lineage(prior, root)
    before = compact(root)
    ext = root["extensions"]
    for key in ("relays", "relay_revocations"):
        ext.pop(key, None)
    files = {}
    index = relay_publication.apply(prior, compact(root), files)
    if index == before:
        return
    names = git("ls-tree", "--name-only", prior).splitlines()
    for name in names:
        if name in (CATALOG_INDEX, relay_catalog.FILE) or name.startswith(INDEX_MARKER):
            continue
        files[name] = blob(prior, name, LIMIT if name == FILE else PART_BYTES)
    files[CATALOG_INDEX] = index
    files[INDEX_MARKER + sha(index)] = b""
    return files, parse(files[FILE])["revision"]


def check_manifest():
    path = OUT / "manifest.json"
    require(digest(path) == os.environ["EXPECTED"], "manifest changed")
    m = json.loads(path.read_bytes())
    source, prior = m["source"], m["prior"]
    require(m["run"] == os.environ["GITHUB_RUN_ID"] and
            m["attempt"] == os.environ["GITHUB_RUN_ATTEMPT"] and
            source == git("rev-parse", "HEAD") == remote(HEAD) and
            m["lock"] == digest(LOCK) and prior == remote(CAT), "baseline changed")
    if m.get("relay_only"):
        require(relay_publication.enabled() and prior, "independent relay publication disabled")
        fetch(CAT, prior)
        files, revision = relay_files(prior)
        require(sha(files[CATALOG_INDEX]) == m["index"] and revision == m["revision"],
                "independent relay target changed")
        return m, files, [prior]
    path = OUT / FILE
    require(path.stat().st_size <= LIMIT and digest(path) == m["sha256"], "bytes changed")
    data = path.read_bytes()
    c = parse(data)
    require(supported_protocol(c), "unsupported base protocol")
    path = OUT / stats.FILE
    require(path.stat().st_size <= stats.MAX_BYTES and digest(path) == m["stats_sha256"],
            "statistics bytes changed")
    observations = path.read_bytes()
    stats.decode(observations, c, m["sha256"])
    path = OUT / ICONS
    require(path.stat().st_size <= ICONS_LIMIT and digest(path) == m["icons_sha256"],
            "icon bytes changed")
    icons = path.read_bytes()
    pack = json.loads(icons)
    require(pack["catalog_id"] == c["catalog_id"] and pack["snapshot_hash"] == m["sha256"],
            "wrong icon snapshot")
    revision = 0
    parent = []
    old = previous_listings = None
    if prior:
        fetch(CAT, prior)
        old = blob(prior, FILE, LIMIT)
        previous = json.loads(old)
        require(previous["catalog_id"] == c["catalog_id"], "identity changed")
        revision = previous["revision"]
        parent = [prior]
        if git("ls-tree", "--name-only", prior, "--", listings.FILE) == listings.FILE:
            previous_listings = blob(prior, listings.FILE, listings.MAX_BYTES)
        if not m["changed"]:
            require(data == old, "unexpected publication")
    else:
        require(os.environ.get("INIT_COMMIT") == source, "initialization not authorized")
    require(c["revision"] == m["revision"] == revision + int(not prior or m["changed"]),
            "unexpected revision")
    # Derive dates only from the checked manifest and its pinned parent.
    # A legacy tree needs one publication even if the catalog bytes are unchanged.
    history = listings.publication(data, prior, old, previous_listings)
    files = {FILE: data, stats.FILE: observations, listings.FILE: history, **icon_files(icons)}
    index = catalog_index(c["catalog_id"], m["sha256"], observations, files)
    if not relay_publication.enabled() and prior:
        if git("ls-tree", "--name-only", prior, "--", CATALOG_INDEX) == CATALOG_INDEX:
            previous_root = parse(blob(prior, CATALOG_INDEX, PART_BYTES))
            require("relay_revocations" not in previous_root["extensions"], "cannot drop relay publication")
    index = relay_publication.apply(prior, index, files)
    # The official GitHub directory listing binds this digest to currentOid.
    marker = INDEX_MARKER + sha(index)
    if (prior and not m["changed"] and previous_listings == history and previous_icons(prior) == icons
            and git("ls-tree", "--name-only", prior, "--", CATALOG_INDEX) == CATALOG_INDEX
            and blob(prior, CATALOG_INDEX, PART_BYTES) == index
            and git("ls-tree", "--name-only", prior, "--", marker) == marker
            and git("ls-tree", "--name-only", prior, "--", stats.FILE) == stats.FILE
            and blob(prior, stats.FILE, stats.MAX_BYTES) == observations):
        print("unchanged", prior, revision)
        return
    return m, {**files, CATALOG_INDEX: index, marker: b""}, parent


def create(endpoint, **body):
    return json.loads(command("gh", "api", f"repos/{REPO}/git/{endpoint}", "--input", "-",
                              data=json.dumps(body, ensure_ascii=False).encode()))["sha"]


def stage():
    result = check_manifest()
    if result is None:
        return
    m, files, parents = result
    entries = []
    for name, data in files.items():
        entry = dict(path=name, mode="100644", type="blob")
        if name.endswith(".part"):
            # A byte boundary can split a UTF-8 character.
            entry["sha"] = create("blobs", content=base64.b64encode(data).decode("ascii"), encoding="base64")
        else:
            entry["content"] = data.decode()
        entries.append(entry)
    tree = create("trees", tree=entries)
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


def generate_publication():
    with tempfile.TemporaryDirectory() as directory:
        try:
            if not os.getenv("CATALOG_REBUILD_TIP"):
                generate(Path(directory))
        except Exception:
            if not relay_publication.enabled():
                raise
            import traceback
            traceback.print_exc()
            print("::error::Marketplace generation failed. Checking independent relay changes.")
            output("rotation_failed", "true")
        if relay_publication.enabled() and not (OUT / "manifest.json").exists():
            relay_only()


if __name__ == "__main__":
    require(os.environ["GITHUB_REPOSITORY"] == REPO and os.environ["GITHUB_REF"] == HEAD and
            os.environ["GITHUB_EVENT_NAME"] in ("push", "workflow_dispatch", "schedule"),
            "trusted branch required")
    if sys.argv[1:] == ["generate"]:
        generate_publication()
    elif sys.argv[1:] == ["stage"]:
        stage()
    elif sys.argv[1:] == ["write"]:
        publish()
    else:
        raise ValueError("expected generate, stage or write")
