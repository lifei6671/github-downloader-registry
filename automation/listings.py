"""Build immutable first-publication dates from the official catalog branch."""
import datetime
import hashlib
import json
from pathlib import Path
import re
import sys

from registry import CAT, LIMIT, command, fetch, git, require

FILE = "listings.json"
BASELINE = Path(__file__).with_name(FILE)
MAX_BYTES = 1 << 20
UTC = "%Y-%m-%dT%H:%M:%SZ"


def dates(index, catalog, snapshot):
    require(index["catalog_id"] == catalog["catalog_id"] and index["revision"] == catalog["revision"]
            and index["snapshot_hash"] == hashlib.sha256(snapshot).hexdigest(), "wrong listing snapshot")
    result = {}
    for entry in index["entries"]:
        key, stamp = entry["package_id"], entry["listed_at"]
        require(key not in result and re.fullmatch(r"github:[1-9][0-9]*", key)
                and datetime.datetime.strptime(stamp, UTC).strftime(UTC) == stamp
                and stamp <= catalog["updated_at"], "invalid first listing")
        result[key] = stamp
    require(all(p["id"] in result for p in catalog["packages"]), "missing first listing")
    return result


def advance(known, catalog):
    for package in catalog["packages"]:
        known.setdefault(package["id"], catalog["updated_at"])


def encode(known, snapshot):
    catalog = json.loads(snapshot)
    index = dict(catalog_id=catalog["catalog_id"], revision=catalog["revision"],
                 snapshot_hash=hashlib.sha256(snapshot).hexdigest(),
                 entries=[dict(package_id=k, listed_at=v) for k, v in sorted(known.items())])
    dates(index, catalog, snapshot)
    data = (json.dumps(index, indent=2) + "\n").encode()
    require(len(data) <= MAX_BYTES, "listing index exceeds publication budget")
    return data


def replay(tip, baseline=None):
    """Require a contiguous history. Artwork-only commits do not change catalog.json."""
    commits = git("rev-list", "--reverse", tip, "--", "catalog.json").splitlines()
    require(commits, "empty catalog history")
    revision, known, identity = 0, {}, None
    for commit in commits:
        snapshot = command("git", "show", commit + ":catalog.json")
        require(len(snapshot) <= LIMIT, "oversized snapshot")
        c = json.loads(snapshot)
        if baseline is not None:
            if c["revision"] < baseline["revision"]:
                continue
            known = dates(baseline, c, snapshot)
            revision = c["revision"] - 1
            baseline = None
        require(c["revision"] == revision + 1 and identity in (None, c["catalog_id"]),
                "incomplete catalog history")
        revision, identity = c["revision"], c["catalog_id"]
        advance(known, c)
    require(baseline is None, "missing listing baseline")
    return encode(known, snapshot)


def bootstrap(prior, old):
    baseline = json.loads(BASELINE.read_bytes())
    gap = json.loads(old)["revision"] - baseline["revision"]
    require(gap >= 0, "catalog predates listing baseline")
    if not gap:
        return baseline
    # During migration even a queued publication can move catalog past the
    # checked-in baseline. Include intervening icon-only commits as needed.
    depth = gap + 1
    while True:
        fetch(CAT, prior, depth=depth)
        count = int(git("rev-list", "--count", prior, "--", "catalog.json"))
        if count > gap:
            return json.loads(replay(prior, baseline))
        require(int(git("rev-list", "--count", prior)) == depth, "incomplete catalog history")
        depth *= 2


def publication(snapshot, prior, old, previous):
    known = {}
    if prior:
        index = json.loads(previous) if previous is not None else bootstrap(prior, old)
        known = dates(index, json.loads(old), old)
    advance(known, json.loads(snapshot))
    return encode(known, snapshot)


if __name__ == "__main__":
    BASELINE.write_bytes(replay(sys.argv[1]))
