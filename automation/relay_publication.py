"""Assemble and re-check the relay module against the protected collection log."""
import os
import subprocess
import time

from policy import parse
from registry import LIMIT, blob, fetch, git, require, supported_protocol
import relay_catalog as rc
from relay_store import ARCHIVE, STATE, load


def enabled():
    return os.getenv("RELAY_PUBLISH") == "true"


def read_tip(commit):
    index = blob(commit, "catalog-index.json", 1 << 20)
    marker = "catalog-index.sha256-" + rc.sha(index)
    require(git("ls-tree", "--name-only", commit, "--", marker) == marker, "missing catalog marker")
    meta = parse(index)
    require(meta["version"] == 1 and meta["catalog_id"] == rc.CATALOG_ID, "wrong registry identity")
    catalog = blob(commit, "catalog.json", LIMIT)
    require(rc.sha(catalog) == meta["snapshot_hash"] and parse(catalog)["catalog_id"] == rc.CATALOG_ID,
            "catalog does not match root")
    extensions = meta["extensions"]
    old = blob(commit, rc.FILE, rc.MAX_BYTES) if "relays" in extensions else None
    rc.previous(extensions, old)
    return meta, old


def identity_history(record):
    history = {}
    for key in ("confirmed", "pending"):
        history = extend_history(history, record.get(key, {}).get("identities", {}).values())
    return history


def extend_history(history, entries):
    result = dict(history)
    for row in entries:
        prior = result.get(row["id"])
        require(not prior or prior == row, "published relay identity reused")
        result[row["id"]] = row
    return result


def protected_policy(record, policy=None):
    if policy is None:
        policy = parse(rc.POLICY.read_bytes())
    for key in ("confirmed", "pending"):
        recorded = record.get(key, {}).get("replacements", [])
        require(policy["replacements"][:len(recorded)] == recorded, "replacement history changed")
    return policy


def desired(extensions, old, now):
    _, state = load(STATE)
    data = rc.SNAPSHOT.read_bytes()
    confirmed = state.get("confirmed", {})
    # A successful merge can race a failed write of its confirmation record.
    # The checked master bytes themselves establish whether that target landed.
    if state.get("target") and state["target"] == state["complete"] and state["target"]["sha256"] == rc.sha(data):
        confirmed = state["target"]
    _, record = load(ARCHIVE)
    policy = protected_policy(record)
    policy["disabled"].extend(state.get("approved", []))
    history = identity_history(record)
    if old is not None:
        history = extend_history(history, parse(old)["entries"])
    module, raw = rc.publication(extensions, old, data, policy, confirmed, now, history.values())
    if raw is not None:
        extend_history(history, parse(raw)["entries"])
    return module, raw


def apply(prior, index, files):
    if not enabled():
        return index
    root = parse(index)
    require(root["catalog_id"] == rc.CATALOG_ID, "unrecognized catalog")
    extensions, old = {}, None
    if prior:
        previous, old = read_tip(prior)
        extensions = previous["extensions"]
    module, raw = desired(extensions, old, int(time.time()))
    root["extensions"].update(module)
    if raw is not None:
        files[rc.FILE] = raw
    result = rc.compact(root)
    require(len(result) <= 1 << 20, "catalog root exceeds budget")
    return result


def verify_lineage(commit, root):
    """Trust only a linear extension of every confirmed and reserved catalog tip."""
    import catalog_head
    _, record = load(ARCHIVE)
    anchors = {}
    for key in ("confirmed", "pending"):
        if key not in record:
            continue
        item = record[key]
        body = item["body"]
        if key == "confirmed":
            require(catalog_head.verify(item["signed"].encode()) == body, "untrusted signature archive")
        require(rc.sha(rc.compact(item["root"])) == body["index_sha256"], "untrusted historical root")
        require(anchors.setdefault(body["commit"], body["index_sha256"]) == body["index_sha256"],
                "conflicting historical roots")
    if not anchors:
        # During migration the remote signed head can predate the independent
        # log. Do not let a missing log bypass the last published baseline.
        from registry import remote
        signed_head = remote(catalog_head.BRANCH)
        if signed_head:
            fetch(catalog_head.BRANCH, signed_head)
            body = catalog_head.verify(blob(signed_head, catalog_head.FILE, catalog_head.MAX_HEAD))
            anchors[body["commit"]] = body["index_sha256"]
        else:
            require(os.environ.get("CATALOG_HEAD_BOOTSTRAP") == "initialize-" + commit,
                    "no trusted marketplace baseline")
    child = None
    # Ordinary publication has zero or one unconfirmed child. Bound recovery
    # to the same history window used for registry PR synchronization.
    for _ in range(33):
        manifest = parse(blob(commit, "catalog.json", LIMIT))
        revision = manifest["revision"]
        require(supported_protocol(manifest) and type(revision) is int and 0 < revision < 2**31,
                "invalid marketplace revision")
        if child:
            next_revision, newer = child
            require(next_revision == revision + int(newer["snapshot_hash"] != root["snapshot_hash"]),
                    "marketplace revision regressed or reused")
            old = root["extensions"].get("relay_revocations")
            if old:
                new = newer["extensions"].get("relay_revocations")
                require(new and new["revision"] >= old["revision"] and set(old["disabled"]) <= set(new["disabled"]),
                        "relay history regressed")
                if old["revision"] == new["revision"]:
                    require(new == old and root["extensions"].get("relays") == newer["extensions"].get("relays"),
                            "relay revision reused")
        if commit in anchors:
            require(rc.sha(rc.compact(root)) == anchors.pop(commit), "wrong historical root")
        if not anchors:
            return
        parents = [line[7:] for line in git("cat-file", "commit", commit).split("\n\n", 1)[0].splitlines()
                   if line.startswith("parent ")]
        require(len(parents) == 1, "catalog ancestry changed")
        child = revision, root
        commit = parents[0]
        try:
            git("cat-file", "-e", commit)
        except subprocess.CalledProcessError:
            fetch(commit, commit)
        root, _ = read_tip(commit)
    raise ValueError("catalog ancestry cannot be confirmed")


def check_signed_target(commit, index, now):
    """Never sign through a stale, incomplete or missing withdrawal."""
    root, old = read_tip(commit)
    require(rc.compact(root) == index, "noncanonical index")
    extensions = root["extensions"]
    if enabled() or "relay_revocations" in extensions or load(STATE)[1].get("approved"):
        require(enabled(), "relay publishing cannot silently downgrade")
        module, raw = desired(extensions, old, now)
        require(extensions.get("relay_revocations") == module["relay_revocations"]
                and extensions.get("relays") == module.get("relays") and old == raw,
                "relay module must be republished before signing")
    verify_market_files(commit, root)
    verify_lineage(commit, root)
    return parse(old)["entries"] if old else []


def verify_icon_parts(root, index, read_part):
    part_size = 1 << 20
    size, parts = index["size"], index["parts"]
    require(index["version"] == 1 and index["catalog_id"] == root["catalog_id"]
            and index["snapshot_hash"] == root["snapshot_hash"] and type(size) is int
            and part_size < size <= 64 * part_size and type(parts) is list
            and len(parts) == (size-1)//part_size + 1, "invalid icon index")
    bundle = bytearray()
    for number, digest in enumerate(parts):
        value = read_part(f"icons-{number}.part", part_size)
        require(len(value) == min(part_size, size-len(bundle)) and rc.sha(value) == digest, "invalid icon part")
        bundle.extend(value)
    require(len(bundle) == size and rc.sha(bundle) == index["sha256"], "invalid icon bundle")
    pack = parse(bundle)
    require(pack["catalog_id"] == root["catalog_id"] and pack["snapshot_hash"] == root["snapshot_hash"],
            "icon bundle from a different snapshot")


def verify_market_files(commit, root):
    import listings
    import stats
    extensions = root["extensions"]
    require({"stats", "icons", "listings"} <= extensions.keys(), "missing required catalog extension")
    snapshot = blob(commit, "catalog.json", LIMIT)
    catalog = parse(snapshot)
    names = git("ls-tree", "--name-only", commit).splitlines()
    require(("icons-index.json" in names) == ("icons_index" in extensions), "unbound icon index")
    count = 0
    for key, filename in (("stats", "stats.json"), ("icons", "icons.json"), ("icons_index", "icons-index.json"),
                          ("listings", "listings.json")):
        if key in extensions:
            content = blob(commit, filename, 1 << 20)
            require(extensions[key] == rc.descriptor(content), "unbound catalog file")
            binding = parse(content)
            require(binding["catalog_id"] == root["catalog_id"] and binding["snapshot_hash"] == root["snapshot_hash"],
                    "catalog extension belongs to a different snapshot")
            if key == "icons_index":
                verify_icon_parts(root, binding, lambda path, limit: blob(commit, path, limit))
                count = len(binding["parts"])
            elif key == "stats":
                stats.decode(content, catalog, root["snapshot_hash"])
            elif key == "listings":
                listings.dates(binding, catalog, snapshot)
    require({name for name in names if name.endswith(".part")} == {f"icons-{i}.part" for i in range(count)},
            "unbound icon parts")
