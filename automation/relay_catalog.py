"""Pure transformations shared by collection, trusted review and publication."""
import hashlib
import json
from pathlib import Path
import re

from policy import parse
from registry import require

DIR = Path("relays")
SNAPSHOT = DIR / "snapshot.json"
POLICY = DIR / "policy.json"
FILE = "relays.json"
CATALOG_ID = "96893f84-8b64-4537-aec9-70cef06f4ec2"
MAX_BYTES = 64 << 10
MAX_AGE = 7 * 86400
OFFICIAL = {"api.github.com", "github.com", "raw.githubusercontent.com",
            "objects.githubusercontent.com", "release-assets.githubusercontent.com"}
FIXED = {"gh-proxy.org": "gh-proxy", "cdn.gh-proxy.org": "gh-proxy-cdn",
         "edgeone.gh-proxy.org": "gh-proxy-edgeone", "ghproxy.net": "ghproxy-net"}
ID = r"reviewed-[a-z0-9][a-z0-9-]{0,53}"
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"


def compact(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(url):
    match = re.fullmatch(r"https://([a-zA-Z0-9.-]+)(?::443)?/?", url)
    if not match:
        return None
    host = match[1].lower().removesuffix(".")
    labels = host.split(".")
    if (host in OFFICIAL or len(labels) < 2 or len(host) > 253 or not all(re.fullmatch(LABEL, label) for label in labels)
            or not re.fullmatch("[a-z][a-z0-9-]*", labels[-1])
            or labels[-1] in {"local", "internal", "localhost", "home", "lan", "arpa", "test", "invalid", "example", "onion"}
            or ".".join(labels[-2:]) in {"example.com", "example.net", "example.org"}):
        return None
    return host


def identity(host):
    return "reviewed-" + sha(host.encode())[:24]


def entry(host, policy):
    return dict(id=identity(host), host=host, group=policy["aliases"].get(host, host))


def rules(policy, identities=()):
    """Replay protected changes in order, never resurrecting a retired ID."""
    require(set(policy) == {"aliases", "blocked", "disabled", "replacements"}, "unknown relay policy")
    disabled = set(policy["disabled"])
    for key in disabled:
        require(key in FIXED.values() or re.fullmatch(ID, key), "invalid disabled ID")
    for host, group in policy["aliases"].items():
        require(canonical("https://" + host) == host and host not in FIXED and
                re.fullmatch("[a-z0-9][a-z0-9.-]{0,252}", group), "invalid alias")
    replacements, history, issued = {}, {}, set()
    for change in policy["replacements"]:
        host, old, key = change["host"], change["old"], change["id"]
        require(canonical("https://" + host) == host and host not in FIXED and re.fullmatch(ID, key)
                and old == replacements.get(host, entry(host, policy))["id"] and key != old
                and key not in history and key not in issued,
                "invalid relay replacement")
        disabled.add(old)
        issued.add(key)
        history[old] = host
        row = dict(id=key, host=host, group=change["group"])
        require(re.fullmatch("[a-z0-9][a-z0-9.-]{0,252}", row["group"]), "invalid relay group")
        if "max_file_bytes" in change:
            limit = change["max_file_bytes"]
            require(type(limit) is int and 0 < limit < 2**63, "invalid relay limit")
            row["max_file_bytes"] = limit
        if "integrity_correction_for" in change:
            corrected = change["integrity_correction_for"]
            require(change.get("reason", "").strip() and corrected and sorted(set(corrected)) == corrected
                    and all(history.get(x) == host for x in corrected), "unproven integrity correction")
            row["integrity_correction_for"] = corrected
        replacements[host] = row
    for host in policy["blocked"]:
        require(canonical("https://" + host) == host, "invalid blocked host")
        disabled.add(FIXED.get(host, identity(host)))
        if host in replacements:
            disabled.add(replacements[host]["id"])
    disabled.update(row["id"] for row in identities if row["host"] in policy["blocked"])
    return replacements, sorted(disabled)


def snapshot(hosts, policy):
    replacements, disabled = rules(policy)
    entries = []
    for host in sorted(set(hosts) - FIXED.keys() - set(policy["blocked"])):
        require(canonical("https://" + host) == host, "invalid relay host")
        row = replacements.get(host, entry(host, policy))
        if row["id"] not in disabled:
            entries.append(row)
    entries.sort(key=lambda row: row["id"])
    require(len({row["id"] for row in entries}) == len(entries), "duplicate relay identity")
    return compact(dict(version=1, entries=entries)) + b"\n"


def document(entries, revision, disabled):
    raw = compact(dict(version=1, catalog_id=CATALOG_ID, revision=revision, entries=entries, disabled=disabled))
    require(len(raw) <= MAX_BYTES, "relay file exceeds 64 KiB")
    return raw


def descriptor(raw):
    return dict(version=1, size=len(raw), sha256=sha(raw))


def previous(extensions, raw):
    revocations = extensions.get("relay_revocations")
    if revocations is None:
        require(raw is None and "relays" not in extensions, "orphan relay file")
        return 1, [], []
    revision, disabled = revocations["revision"], revocations["disabled"]
    require(revocations["version"] == 1 and type(revision) is int and revision > 0 and
            sorted(set(disabled)) == disabled, "invalid relay revocations")
    if raw is None:
        require("relays" not in extensions, "missing relay file")
        return revision, disabled, None
    entries = parse(raw)["entries"]
    require(extensions["relays"] == descriptor(raw) and raw == document(entries, revision, disabled),
            "unbound relay data")
    return revision, disabled, entries


def publication(extensions, old, data, policy, confirmed, now, history=()):
    """Keep cumulative revocations and independently version full/revocations-only roots."""
    revision, prior, before = previous(extensions, old)
    _, disabled = rules(policy, [*history, *(before or [])])
    disabled = sorted(set(disabled).union(prior))
    entries = None
    if confirmed.get("sha256") == sha(data) and 0 <= now - confirmed["at"] < MAX_AGE:
        try:
            rows = parse(data)["entries"]
            require(compact(dict(version=1, entries=rows)) + b"\n" == data, "invalid relay snapshot")
            # Maintenance can withdraw a known definition immediately, including
            # before the next full collection. Only a new round can add hosts.
            allowed = parse(snapshot((item["host"] for item in rows), policy))["entries"]
            previous_by_id = {item["id"]: item for item in (before or [])}
            for row in allowed:
                last = previous_by_id.get(row["id"])
                require(not last or last == row, "relay identity changed in place")
            # Maintenance may withdraw a superseded definition now, but new
            # identities still require a reviewed, complete snapshot.
            approved = {row["id"]: row for row in rows}
            entries = [row for row in allowed if row["id"] not in disabled and approved.get(row["id"]) == row]
            document(entries, revision + 1, disabled)
        except (KeyError, TypeError, ValueError) as error:
            print("::error::Relay snapshot rejected, publishing revocations only:", error)
            entries = None
    else:
        print("::warning::Missing or stale complete collection, publishing relay revocations only")
    if entries != before or disabled != prior:
        revision += 1
    root = dict(relay_revocations=dict(version=1, revision=revision, disabled=disabled))
    raw = None
    if entries is not None:
        raw = document(entries, revision, disabled)
        root["relays"] = descriptor(raw)
    return root, raw
