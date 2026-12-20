"""Match isolated counter observations to a trusted replay before scoring."""
from datetime import datetime
import re
from statistics import median
from candidates import DAY, eligible
from policy import check, parse, dictionary

MAX_QUALITY = 8 << 20
MAX_COUNTER = (1 << 63) - 1


def index(records, key):
    check(type(records) is list)
    result = {}
    for row in records:
        check(type(row) is dict)
        value = row.get(key)
        check(type(value) is str and value.isascii() and value.isdecimal() and
              0 < int(value) <= MAX_COUNTER and value not in result)
        result[value] = row
    return result


def read_quality(data, sample):
    check(len(data) <= MAX_QUALITY and not sample.get("partial"))
    doc = parse(data)
    check(type(doc) is dict and set(doc) == {"version", "rows"} and
          type(doc["version"]) is int and doc["version"] == 1)
    rows = index(doc["rows"], "repository_id")
    rid = sample["repository"]["id"]
    check(set(rows) == {rid})
    row = rows[rid]
    check(row.keys() <= {"repository_id", "observed_at", "created_at", "releases"} and
          row.get("observed_at") == sample["observed_at"] and
          type(row.get("created_at", "")) is str)
    expected = index(sample.get("releases", []), "release_id")
    releases = index(row.get("releases", []), "release_id")
    check(expected.keys() == releases.keys())
    for key, release in releases.items():
        check(expected[key]["complete"] and release.keys() <= {"release_id", "assets"})
        assets = index(release.get("assets", []), "asset_id")
        check(assets.keys() == index(expected[key].get("assets", []), "asset_id").keys())
        for asset in assets.values():
            check(asset.keys() <= {"asset_id", "download_count"})
            if "download_count" in asset:
                count = asset["download_count"]
                check(type(count) is int and 0 <= count <= MAX_COUNTER)
    return row


def qualified_assets(plan, policy, history, now):
    """Only score a successful recheck and trial build, never search results."""
    check(history.get("complete") and eligible(policy, plan["id"], now, history) == "eligible")
    sample = plan["sample"]
    package = parse(plan["package"])
    check(plan["status"] == "ready" and plan["aggregate"]["bytes"] > 0
          and package["repository"] == sample["repository"]
          and sample["repository"]["id"] == plan["id"] and package.get("category_id")
          and sample.get("license") in policy["discovery"]["licenses"]
          and not any(sample.get(k) for k in ("partial", "archived", "fork", "private")))
    releases = index(sample["releases"], "release_id")
    check(len(releases) == 4 and all(x["complete"] for x in releases.values()))
    targets = {k: set() for k in releases}
    profiles = {p["id"] for p in package["profiles"]}
    check(profiles)
    for pid in profiles:
        reviews = [x for x in plan["reviews"] if x["id"] == pid]
        check(len(reviews) == 4 and {v["release_id"] for v in reviews} == releases.keys())
        for review in reviews:
            key = review["release_id"]
            aid = review["target_id"]
            check(review.get("hit_ids") == [aid] and not review["missing"] and not review["extra"]
                  and aid in index(releases[key]["assets"], "asset_id"))
            targets[key].add(aid)
    return targets


def tier(cfg, key, value):
    if value is None:
        return None
    return max((points for cutoff, points in cfg[key].items()
                if (value <= int(cutoff) if key == "maintenance" else value >= int(cutoff))), default=0)


def grade(cfg, total):
    if total is None:
        return "manual"
    if total >= cfg["priority"]:
        return "priority"
    return "regular" if total >= cfg["regular"] else "observe"


def score(cfg, maintenance, age, downloads, cadence, hashes, matches):
    metrics = dict(maintenance=maintenance, age=age, downloads=downloads, cadence=cadence)
    parts = {k: tier(cfg, k, v) for k, v in metrics.items()}
    parts["digest"] = cfg["digest"] * hashes // matches
    missing = [k for k, v in parts.items() if v is None]
    lo = sum(v for v in parts.values() if v is not None)
    hi = lo + sum(max(cfg[k].values()) for k in missing)
    total = None if missing else lo
    return dict(version=cfg["version"], parts=parts, total=total, grade=grade(cfg, total),
                interval=[lo, hi], missing=missing, hashes=hashes, matches=matches)


def observed(value, now):
    if not isinstance(value, str) or not value.endswith("Z"):
        return None
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if instant.timestamp() < 0 or instant.timestamp() > now:
        return None
    return instant


def age_days(instant, now):
    return int((now - instant.timestamp()) // DAY) if instant else None


def evaluate(plan, policy, history, now):
    targets = qualified_assets(plan, policy, history, now)
    sample, obs = plan["sample"], plan["observation"]
    check(obs["repository_id"] == plan["id"] and obs["observed_at"] == sample["observed_at"])
    counters = index(obs["releases"], "release_id")
    created = observed(obs.get("created_at"), now)
    dates, representatives, missing = [], [], []
    matches = hashes = 0
    for pos, rel in enumerate(sample["releases"]):
        rid = rel["release_id"]
        dates.append(observed(rel.get("published_at"), now))
        assets = index(rel["assets"], "asset_id")
        values = index(counters[rid]["assets"], "asset_id")
        candidates = []
        for aid in sorted(targets[rid], key=int):
            asset = assets[aid]
            matches += 1
            hashes += bool(re.fullmatch("[a-fA-F0-9]{64}", asset.get("sha256", "")))
            if not pos:
                continue
            n = values[aid].get("download_count")
            if type(n) is not int or not 0 <= n <= MAX_COUNTER:
                missing.append([rid, aid])
            else:
                candidates.append(dict(release_id=rid, asset_id=aid, count=n, name=asset["name"]))
        if candidates:
            representatives.append(max(candidates, key=lambda x: x["count"]))
    downloads = None if missing else median(x["count"] for x in representatives)
    cadence = len({dt.date() for dt in dates}) if all(dates) else None
    result = score(policy["quality"], age_days(dates[0], now), age_days(created, now),
                   downloads, cadence, hashes, matches)
    result.update(missing_counts=missing, representatives=representatives, median=downloads,
                  created_at=obs.get("created_at"), observed_at=sample["observed_at"],
                  published={r["release_id"]: r.get("published_at") for r in sample["releases"]})
    return result


def platforms(package):
    result = set()
    for p in package.get("profiles", []):
        system, cpu = p["os"], p["arch"]
        if system in ("any", "other") or cpu in ("any", "other"):
            continue
        product = p.get("product", "")
        role = "server" if re.search(r"(?:^|[ ._-])server(?:$|[ ._-])", product, re.I) else "client"
        cpus = ("amd64", "arm64") if system == "darwin" and cpu == "universal" else (cpu,)
        result.update((role, system, arch) for arch in cpus if arch != "universal")
    return result


def compare(package, catalog, purposes):
    tags = set(package.get("tags", [])) & purposes.keys()
    peers, covered = [], set()
    for other in catalog["packages"]:
        if other.get("category_id") != package["category_id"] or other["repository"]["id"] == package["repository"]["id"]:
            continue
        overlap = tags.intersection(other.get("tags", []))
        if overlap:
            peers.append(dict(id=other["repository"]["id"], tags=sorted(overlap)))
            covered.update(platforms(other))
    peers.sort(key=lambda p: (-len(p["tags"]), int(p["id"])))
    targets = platforms(package)
    return dict(peers=peers[:3], comparable=bool(peers), platforms=sorted(targets),
                additional=sorted(targets - covered) if peers else [])


def rank_key(row):
    return (-row["quality"]["total"], -len(row["comparison"]["additional"]),
            -int(row["star_band"] is True), int(row["id"]))


def capacity(slots, cfg):
    return min(2 * slots, cfg["max_pool"]) if cfg["mode"] == "active" else slots


def select(plans, policy, history, now, catalog, slots):
    """Recompute from frozen counters. Ranking metadata is never trusted input."""
    purposes = dictionary()["purposes"]
    ready = []
    check(len({p["id"] for p in plans}) == len(plans))
    for order, plan in enumerate(plans, 1):
        plan["original_rank"] = order
        plan["quality"] = evaluate(plan, policy, history, now)
        plan["comparison"] = compare(parse(plan["package"]), catalog, purposes)
        plan["star_band"] = (None if plan.get("stars") is None else
                             plan["stars"] >= policy["discovery"]["star_reference"])
        plan["rank"] = None
        plan["selection"] = plan["quality"]["grade"]
        if plan["selection"] in ("priority", "regular"):
            ready.append(plan)
    ranked = sorted(ready, key=rank_key)
    for n, plan in enumerate(ranked, 1):
        plan["rank"] = n
        plan["selection"] = "selected" if n <= slots else "overflow"
    return ranked[:slots]


def reschedule(state, plan, item, now, cfg):
    rid = plan["id"]
    if plan["selection"] == "observe":
        state["evaluated"][rid] = now + cfg["cooldown_days"] * DAY
    if plan["selection"] == "overflow":
        state["evaluated"].pop(rid, None)
        state["queue"].append(item)
