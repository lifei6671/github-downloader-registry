"""Offline comparison from immutable scan and review artifacts. No submission output."""
import hashlib
import json
import os
from pathlib import Path
import sys

from classification import classify, metadata
from discovery_state import REPORT, STATE
from policy import check, dictionary, load, parse
from quality import index, read_quality, select
from registry import LOCK, digest

ROOT = Path(__file__).resolve().parent
REFERENCE = ROOT / "testdata/market_reviewed.json"
MAX_REPORT = 1 << 20


def predictions(policy, decisions, entries):
    results = []
    for item in decisions:
        if "classification" not in item:
            continue
        rid = item["id"]
        row = dict(id=rid, classification=item["classification"], reason=item["reason"])
        if policy["classification"]["mode"] != "off":
            row["metadata"] = entries[rid]["metadata"]
        if policy["classification"]["mode"] == "report":
            row["shadow"] = classify(policy["classification"], row["metadata"])
        results.append(row)
    return results


def migrated_catalog(old):
    # Overlay only the reviewed baseline. Already migrated or new packages
    # retain the categories and tags approved in their own revision.
    reviewed = parse(REFERENCE.read_bytes())
    vocab = dictionary()
    if {item["id"] for item in old["categories"]} == set(vocab["categories"]):
        return old
    packages = []
    for package in old["packages"]:
        answer = reviewed.get(package["repository"]["id"])
        if (answer and not package.get("tags") and package["category_id"] == answer["previous"]
                and package["name"] == answer["name"]):
            check(answer["category_id"] in vocab["categories"])
            check(set(answer["tags"]) <= vocab["purposes"].keys() | set(vocab["forms"]))
            package = dict(package, category_id=answer["category_id"], tags=answer["tags"])
        packages.append(package)
    return dict(old, packages=packages)


def compare(policy, report, request, state, capture, old):
    identity = report["identity"]
    check(identity == request["identity"] == capture["identity"] and
          all(state[k] == v for k, v in identity.items()), "different runs")
    check(report["observed"] == state["timestamp"] and report["catalog_sha"] == state["catalog_sha"]
          and old["catalog_id"] == identity["catalog"] and old["revision"] == report["revision"] == state["revision"])
    check(not report["counts"].get("incomplete") and not report["counts"].get("cooldown")
          and state.get("history", {}).get("complete"), "incomplete scan")
    entries = capture["entries"]
    decisions = predictions(policy, report["decisions"], entries)
    actual = [plan["id"] for plan in report["plans"]]
    output = dict(version=1, read_only=True, identity=identity, observed=report["observed"],
                  revision=old["revision"], catalog_sha=report["catalog_sha"], snapshot=state["snapshot"],
                  slots=report["slots"], actual=actual, decisions=decisions,
                  modes={k: policy[k]["mode"] for k in ("classification", "quality")})
    if policy["quality"]["mode"] != "report":
        return output
    # Quality has a fixed cohort and K. Record unresolved classification
    # separately, so a simulated rank cannot be mistaken for joint approval.
    output["classification_pending"] = [d["id"] for d in decisions
                                        if d["id"] in actual and "shadow" in d and not d["shadow"]["category"]]
    rows = index(request["rows"], "id")
    by_id = index(decisions, "id")
    pool = []
    for plan in report["plans"]:
        rid = plan["id"]
        sample, entry = rows[rid]["sample"], entries[rid]
        check(sample["repository"]["id"] == rid)
        if policy["classification"]["mode"] != "off":
            check(entry["metadata"] == metadata(sample))
        if entry["observation"] is None:
            output.setdefault("missing_observations", []).append(rid)
            continue
        data = json.dumps(dict(version=1, rows=[entry["observation"]])).encode()
        obs = read_quality(data, sample)
        # Keep the verified release/profile evidence, join counters only to the
        # original inspection and simulate classification on a package copy.
        package = parse(plan["package"])
        decision = by_id[rid].get("shadow")
        if decision:
            if decision["category"]:
                package.update(category_id=decision["category"], tags=decision["tags"])
            else:
                package["tags"] = []
        pool.append(dict(plan, sample=sample, observation=obs, stars=entry["stars"],
                         package=json.dumps(package)))
    if output.get("missing_observations"):
        return output
    catalog = migrated_catalog(old)
    selected = select(pool, policy, state["history"], report["observed"], catalog, report["slots"])
    output.update(reference_sha256=digest(REFERENCE), suggested=[p["id"] for p in selected],
                  ranking=[{key: p[key] for key in ("id", "original_rank", "rank", "selection",
                                                   "quality", "comparison", "star_band")} for p in pool])
    return output


def main(folder):
    policy = load()
    check(any(policy[k]["mode"] == "report" for k in ("classification", "quality")))
    report = parse((folder/REPORT).read_bytes())
    identity = report["identity"]
    check(identity["policy"] == digest(ROOT/"policy.json") and identity["tool"] == digest(LOCK)
          and identity["base"] == os.environ["GITHUB_SHA"]
          and identity["run"] == int(os.environ["GITHUB_RUN_ID"])
          and identity["attempt"] == int(os.environ["GITHUB_RUN_ATTEMPT"]))
    state = parse((folder/STATE).read_bytes())
    catalog = (folder/"comparison-catalog.json").read_bytes()
    check(hashlib.sha256(catalog).hexdigest() == state["snapshot"])
    result = compare(policy, report, parse((folder/"input.json").read_bytes()), state,
                     parse((folder/"comparison-input.json").read_bytes()), parse(catalog))
    raw = json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    check(len(raw) <= MAX_REPORT, "comparison too large")
    (folder/"comparison.json").write_bytes(raw)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as summary:
        print("## Read-only comparison", file=summary)
        print("Inspected", len(result["decisions"]), "verified", len(result["actual"]),
              "missing observations", len(result.get("missing_observations", [])), file=summary)
        for item in result.get("ranking", []):
            print("-", item["id"], item["original_rank"], "->", item["rank"],
                  item["quality"]["interval"], item["selection"], file=summary)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
