"""Versioned repository observations. Never put these fields into the v1 catalog."""
import datetime
import hashlib
import json

from policy import parse
from registry import require, supported_protocol

FILE = "stats.json"
VERSION = 1
MAX_BYTES = 1 << 20
FIELDS = ("stars", "language", "topics")
UTC = "%Y-%m-%dT%H:%M:%SZ"


def timestamp(stamp):
    require(isinstance(stamp, str) and datetime.datetime.strptime(stamp, UTC).strftime(UTC) == stamp,
            "invalid repository observation time")
    return stamp


def validate(row):
    require(isinstance(row, dict) and "checked_at" in row, "invalid repository observation")
    checked = timestamp(row["checked_at"])
    if "stars" in row:
        require(type(row["stars"]) is int and 0 <= row["stars"] < 1 << 63, "invalid star count")
    if "language" in row:
        lang = row["language"]
        require(isinstance(lang, str) and (not lang or lang.strip()) and len(lang.encode()) <= 1024,
                "invalid language")
    if "topics" in row:
        topics = row["topics"]
        require(isinstance(topics, list) and len(topics) <= 20
                and all(isinstance(t, str) and t.strip() and len(t) <= 128 for t in topics),
                "invalid repository topics")
    for key in FIELDS:
        if key + "_at" in row:
            require(key in row and timestamp(row[key + "_at"]) <= checked, "invalid field time")


def decode(data, catalog, snapshot):
    require(len(data) <= MAX_BYTES, "statistics exceed publication budget")
    value = parse(data)
    require(type(value["version"]) is int and value["version"] == VERSION
            and value["catalog_id"] == catalog["catalog_id"] and value["snapshot_hash"] == snapshot
            and isinstance(value["apps"], list), "wrong statistics binding")
    repos = {p["id"]: p["repository"] for p in catalog["packages"]}
    result = {}
    for row in value["apps"]:
        key = row["package_id"]
        require(key in repos and repos[key] == row["repository"] and key not in result,
                "wrong statistics repository")
        validate(row)
        result[key] = row
    return result


def merge(pkg, old, update):
    # An older CLI may supply stars and language but never Topics. Keep the
    # original time of each retained field across a partial response or rollback.
    result = dict(package_id=pkg["id"], repository=pkg["repository"])
    times = {}
    for source in (old, update):
        for key in FIELDS:
            if key in source:
                stamp = source.get(key + "_at", source["checked_at"])
                if key not in times or stamp > times[key]:
                    result[key], times[key] = source[key], stamp
    if times:
        result["checked_at"] = max(times.values())
        for key, stamp in times.items():
            if stamp != result["checked_at"]:
                result[key + "_at"] = stamp
        return result


def publication(snapshot, previous, observations, pack):
    catalog = parse(snapshot)
    require(supported_protocol(catalog), "unsupported base protocol")
    require(pack["catalog_id"] == catalog["catalog_id"] and pack["snapshot_hash"] == hashlib.sha256(snapshot).hexdigest(),
            "wrong icon snapshot")
    # First publication and previously released tools can seed two known
    # fields from the compatibility pack. Never synthesize Topics from tags.
    legacy = {app["package_id"]: app for app in pack.get("apps", [])}
    current = observations if observations is not None else {}
    require(isinstance(current, dict) and current.keys() <= {p["id"] for p in catalog["packages"]},
            "unexpected statistics package")
    rows = []
    for pkg in catalog["packages"]:
        key = pkg["id"]
        prior = previous.get(key, {})
        if prior.get("repository") != pkg["repository"]:
            prior = {}
        update = current.get(key)
        if key in current:
            validate(update)
        elif observations is None or not prior:
            app = legacy.get(key, {})
            if app.get("repository") == pkg["repository"]:
                update = {k: app[k] for k in ("checked_at", "stars", "language") if k in app}
                validate(update)
        row = merge(pkg, prior, update or {})
        if row:
            rows.append(row)
    value = dict(version=VERSION, catalog_id=catalog["catalog_id"], snapshot_hash=pack["snapshot_hash"], apps=rows)
    data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    require(len(data) <= MAX_BYTES, "statistics exceed publication budget")
    return data
