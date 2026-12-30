"""Run only on the reviewed master. Candidate data never changes the working tree."""
from collections import Counter
from contextlib import contextmanager
import hashlib
import json
import subprocess
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

from classification import decide, metadata, verify_decision
from quality import capacity, read_quality, reschedule, select
from candidates import defer, eligible, evaluated, meets_star_minimum, remaining, rotate
from discovery_state import (Budget, ledger, restore, STATE, REPORT, RECORD_VERSION, WORKFLOW, TEST_WORKFLOW,
                             ISSUE_WORKFLOW, COOLDOWN, COOLDOWN_LIMIT)
from model import encode
from policy import load, check, parse
from registry import (HEAD, REPO, SOURCE, CAT, LOCK, LIMIT, STATE_LIMIT, PACKAGE, acquire, command, copy_source,
                      digest, fetch, git, remote, blob, run_cli, CandidateDeferred)
import re

TEMP = Path(os.environ.get("RUNNER_TEMP", tempfile.gettempdir()))
WORK = TEMP / "discovery"
POLICY = Path("automation/policy.json")
SOURCE_FILE = Path("catalog.source.json")
MAX_REPORT = 1 << 20
SUBMISSION_RESERVE = 40
ALLOWED = ("workflow_dispatch", "schedule", "issues")


def save(path, obj, limit=LIMIT):
    body = encode(obj).encode()
    check(len(body) <= limit, "report too large")
    path.write_bytes(body)


@contextmanager
def record_limit(directory, identity, budget):
    try:
        yield
    finally:
        now = int(time.time())
        if budget.cooldown > now:
            directory.mkdir(exist_ok=True)
            save(directory/COOLDOWN, dict(identity, timestamp=now, cooldown=budget.cooldown), COOLDOWN_LIMIT)


def save_report(report):
    if len(encode(report).encode()) > MAX_REPORT:
        for plan in report["plans"] + report["pool"]:
            plan.pop("media", None)
            plan.pop("excerpt", None)
        for item in report.get("decisions", []):
            # These details already exist on the verified pool entries.
            item.pop("comparison", None)
            item.pop("quality", None)
    save(WORK/REPORT, report, MAX_REPORT)


def can_expand(budget, slots, verified, now):
    # Preserve rechecks for the existing pool, submission and final ledger calls.
    reserve = 25 * verified + 15 * slots + 10
    return (slots > 0 and budget.cooldown <= now and budget.left >= reserve + 45
            and budget.deadline - now >= reserve + 90)


def binding(base, catalog):
    return dict(version=RECORD_VERSION, repo=SOURCE, catalog=catalog["catalog_id"],
                base=base, policy=digest(POLICY), tool=digest(LOCK),
                run=int(os.environ["GITHUB_RUN_ID"]), attempt=int(os.environ["GITHUB_RUN_ATTEMPT"]))


def issue_run():
    return (os.environ.get("GITHUB_EVENT_NAME") in ("issues", "schedule")
            and os.environ.get("GITHUB_WORKFLOW_REF") == REPO+"/"+ISSUE_WORKFLOW+"@"+HEAD)


class BaselineChanged(ValueError):
    """The trusted checkout or publication was superseded before submission."""


def require_baseline(expected, actual):
    check(actual, "missing baseline ref")
    if expected != actual:
        raise BaselineChanged("submission baseline changed")


def guard():
    allowed = [REPO+"/"+WORKFLOW+"@"+HEAD]
    if os.environ["GITHUB_EVENT_NAME"] == "issues":
        allowed = [REPO+"/"+ISSUE_WORKFLOW+"@"+HEAD]
    if os.environ["GITHUB_EVENT_NAME"] == "schedule":
        allowed.append(REPO+"/"+ISSUE_WORKFLOW+"@"+HEAD)
    if os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch":
        allowed.append(REPO+"/"+TEST_WORKFLOW+"@"+HEAD)
    check(os.environ["GITHUB_WORKFLOW_REF"] in allowed and os.environ["GITHUB_REPOSITORY"] == REPO and os.environ["GITHUB_REPOSITORY_ID"] == SOURCE
          and os.environ["GITHUB_REF"] == HEAD and os.environ["GITHUB_EVENT_NAME"] in ALLOWED
          and os.environ["GITHUB_RUN_ATTEMPT"] == "1" and git("rev-parse", "HEAD") ==
          os.environ["GITHUB_SHA"], "not current trusted master")
    require_baseline(os.environ["GITHUB_SHA"], remote(HEAD))


def check_published(source, catalog, packages):
    # v1 publishes icon_url separately in icons.json. All other definition
    # fields must already be public before we can trial a single addition.
    definitions = []
    for path in packages.glob("*/*.json"):
        package = parse(path.read_bytes())
        package.pop("icon_url", None)
        definitions.append(package)
    if not (all(catalog.get(k) == v for k, v in source.items())
            and sorted(definitions, key=lambda p: p["id"]) == sorted(catalog["packages"], key=lambda p: p["id"])):
        raise BaselineChanged("catalog is behind master; check Publish catalog before starting a new submission")


def snapshot(directory, *, for_submission=False):
    sha = remote(CAT)
    fetch(CAT, sha)
    path = directory / "previous.json"
    path.write_bytes(blob(sha, "catalog.json", LIMIT))
    old = parse(path.read_bytes())
    source = parse(SOURCE_FILE.read_bytes())
    check(old["catalog_id"] == source["catalog_id"])
    if for_submission:
        check_published(source, old, Path("packages"))
    return sha, path, old


def known(old):
    ids = {x["repository"]["id"] for x in old["packages"]}
    ids.update(parse(p.read_bytes())["repository"]["id"] for p in Path("packages").glob("*/*.json"))
    return ids


def cli(tool, request, budget):
    offline = request["mode"] == "replay"
    if not offline:
        budget.charge(0)
        check(budget.left > 0)
        request["budget"] = budget.left
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        save(tmp/"input", request)
        out = tmp/"out"
        summary = parse(command(tool, "discover", ".", tmp/"input", out, timeout=min(780, max(1, budget.deadline-int(time.time())))))
        report = parse((out/"report.json").read_bytes())
        check(summary["requests"] == report["requests"] and report["version"] == 1)
        if not offline:
            check(0 <= report["requests"] <= budget.left)
            budget.left -= report["requests"]
            budget.cooldown = max(budget.cooldown, report.get("cooldown", 0))
            budget.last = time.monotonic()
        if request["mode"] == "search":
            return report
        check(len(report["rows"]) == 1)
        row = report["rows"][0]
        if (out/"replay.json").exists():
            row["sample"] = parse((out/"replay.json").read_bytes())["samples"][0]
        if request.get("quality") and (out/"quality-input.json").is_file():
            path = out/"quality-input.json"
            try:
                check(path.stat().st_size <= LIMIT)
                row["observation"] = read_quality(path.read_bytes(), row["sample"])
            except (ValueError, TypeError, KeyError, OSError, OverflowError, RecursionError):
                # Active selection requires the observation below. A broken
                # optional sidecar must not invalidate the legacy inspection.
                print("Quality observation unavailable", row.get("id"))
        if "path" in row:
            check(re.fullmatch(PACKAGE, row["path"]))
            p = out/row["path"]
            check(p.is_file() and not p.is_symlink() and digest(p) == row["definition"])
            row["package"] = p.read_text(encoding="utf8")
        return row


def collect(tool, policy, budget, state, now, targeted, capture=None):
    cfg = policy["discovery"]
    history = state["history"]
    slots = remaining(policy["submission"], history, now)
    ranking = policy["quality"]["mode"] == "active"
    limit = capacity(slots, policy["quality"])
    counts = Counter()
    if not history.get("complete"):
        counts["incomplete"] = 1
        return [], counts
    blocked = set(history["known"]) | {rid for p in history["records"].values()
                                     for rid in p["ids"] if eligible(policy, rid, now, history) != "eligible"}
    if targeted:
        if policy["submission"]["dry_run"] and slots:
            # Exercise the real topic cursor, without inspecting unapproved IDs.
            rotate(dict(cfg, max_search_pages_per_run=1), state, lambda q: cli(tool, q, budget),
                   blocked | {x["id"] for x in targeted}, counts, now)
        candidates = [item for item in targeted if meets_star_minimum(cfg, item.get("stars"))]
        counts["stars"] += len(targeted) - len(candidates)
    elif slots:
        candidates = rotate(cfg, state, lambda q: cli(tool, q, budget), blocked, counts, now,
                            policy["classification"], ranking, single_slot=limit == 1)
    else:
        candidates = []
    rows = []
    decisions = state["decisions"] = []
    counts["input"] = len(candidates)
    for item in candidates:
        rid = item["id"]
        decision = dict(id=rid, name=item["name"], reason="inspection interrupted")
        decisions.append(decision)
        reason = eligible(policy, rid, now, history)
        if reason != "eligible":
            decision["reason"] = reason
            counts[reason] += 1
            continue
        expanding = ranking and len(rows) >= slots
        if (len(rows) >= limit or expanding and not can_expand(budget, slots, len(rows), time.time())
                or budget.left < 45 + 25*len(rows) or budget.cooldown > now or
                time.monotonic()-budget.started > 680):
            decision["reason"] = "pending"
            counts["pending"] += len(candidates) - len(decisions) + 1
            break
        request = dict(version=1, mode="inspect", repositories=[item["name"]],
                       graphql=cfg["graphql"], materials=policy["ai"]["enabled"])
        if ranking or policy["quality"]["mode"] == "report":
            request["quality"] = True
        result = cli(tool, request, budget)
        decision["reason"] = result.get("reason", result["status"])
        sample = result.get("sample", {})
        if result["status"] == "deferred":
            counts["deferred"] += 1
            defer(item, now, budget.cooldown)
            continue
        if ranking and result.get("package") and "observation" not in result:
            counts["incomplete"] += 1
            decision["reason"] = "missing quality evidence"
            break
        if result.get("id") != rid or sample.get("license") not in cfg["licenses"]:
            decision["reason"] = "identity_or_license"
            counts["identity_or_license"] += 1
            if not targeted:
                evaluated(state, [rid], now)
            continue
        counts[result["status"]] += 1
        prediction, proof = decide(policy, sample)
        decision["classification"] = prediction
        classifier = policy["classification"]
        if classifier["mode"] == "active":
            decision["metadata"] = metadata(sample)
        if capture is not None:
            entry = {}
            if classifier["mode"] != "off":
                entry["metadata"] = metadata(sample)
            if policy["quality"]["mode"] == "report":
                entry.update(observation=result.get("observation"), stars=item.get("stars"))
            capture[rid] = entry
        row = dict(name=result["name"], id=rid, sample=sample, topics=sample.get("topics", []),
                   description=sample.get("description", ""), excerpt=result.get("excerpt", ""),
                   media=result.get("media", []), category=prediction["category"], class_proof=proof,
                   conflict=prediction.get("reason") == "conflict", reason=result.get("reason"), status=result["status"])
        if result.get("package") and not row["conflict"] and row["category"]:
            # Keep these IDs in the checkpoint until the whole batch verifies.
            decision["reason"] = "awaiting verification"
            if ranking:
                row.update(observation=result["observation"], candidate=item)
            rows.append(row)
        else:
            counts["manual_review"] += 1
            if not targeted:
                evaluated(state, [rid], now)
        if len(rows) >= 10:
            break
    if counts["incomplete_pages"] or budget.cooldown > now:
        counts["incomplete"] += 1
    counts["inspected"] = sum("classification" in d for d in decisions) + counts["deferred"] + counts["identity_or_license"]
    return rows, counts


def reporting(policy):
    return any(policy[key]["mode"] == "report" for key in ("classification", "quality"))


def scan(tmp, policy):
    guard()
    base = git("rev-parse", "HEAD")
    sha, previous, old = snapshot(tmp, for_submission=True)
    tool = acquire(tmp, parse(LOCK.read_bytes()))
    command(tool, "validate", previous)
    identity = binding(base, old)
    budget, now = Budget(), int(time.time())
    current = int(os.environ["GITHUB_RUN_NUMBER"]) if os.environ["GITHUB_WORKFLOW_REF"].endswith(
        "/discover.yml@refs/heads/master") else sys.maxsize
    state = dict(identity, cursor=0, queue=[], cooldown=0)
    state.update(timestamp=now, revision=old["revision"], snapshot=digest(previous), catalog_sha=sha)
    rows, counts = [], Counter()
    state["run_number"] = int(os.environ["GITHUB_RUN_NUMBER"])
    capture = {} if reporting(policy) else None
    initial_cursor = 0
    try:
        state.update(restore(budget.api, identity, now, current, bool(policy["submission"]["test_ids"])))
        initial_cursor = state["cursor"]
        if state["cooldown"] > now:
            counts["cooldown"] += 1
        else:
            state["history"] = ledger(budget.api, known(old), state.setdefault("history", {}),
                                      int(os.environ.get("BOT_ID") or 0), now)
            targets = policy["submission"]["test_ids"]
            selected = os.environ.get("TEST_ID")
            check(not selected or selected in targets, "unknown test ID")
            pinned = []
            for rid in ([selected] if selected else targets):
                item = budget.get("repositories/"+rid)
                check(not item["private"] and str(item["id"]) == rid)
                pinned.append(dict(id=rid, name=item["full_name"], stars=item.get("stargazers_count")))
            rows, counts = collect(tool, policy, budget, state, now, pinned, capture)
    except (ValueError, KeyError, TypeError, subprocess.SubprocessError, OSError) as exc:
        print("Discovery paused", type(exc).__name__)
        counts["incomplete"] += 1
        rows = []
    finally:
        state["cooldown"] = max(state["cooldown"], budget.cooldown)
        if counts.get("incomplete"):
            state["cursor"] = initial_cursor
            for decision in state.get("decisions", []):
                if decision["reason"] == "awaiting verification":
                    decision["reason"] = "batch incomplete"
            rows = []
        for item in state["queue"]:
            if len(encode(item)) > 4096:
                item.pop("topics", None)
        if len(encode(state).encode()) > STATE_LIMIT:
            state.pop("history", None)
        save(WORK/STATE, state, STATE_LIMIT)
    prompt = dict(categories=old["categories"], rows=[
        {k: x[k] for k in ("name", "id", "topics", "description", "excerpt")} for x in rows],
        cache=state.get("cache", {}))
    save(TEMP/"prompt.json", prompt)
    save(WORK/"input.json", dict(identity=identity, rows=rows, counts=counts, left=budget.left,
                                 deadline=budget.deadline))
    if capture is not None:
        try:
            shutil.copyfile(previous, WORK/"comparison-catalog.json")
            save(WORK/"comparison-input.json", dict(identity=identity, entries=capture))
        except (OSError, ValueError) as error:
            print("Comparison inputs unavailable", type(error).__name__)
    print("scan", dict(counts), "selected", len(rows), "remaining", budget.left)


def apply_icon(result, hints):
    # The locked discover CLI has no icon input. Rebuild this one
    # publisher-only field identically after replay and fresh verification.
    if hints and hints.get("icon"):
        package = parse(result["package"])
        check("icon_url" not in package)
        package["icon_url"] = hints["icon"]
        data = json.dumps(package, ensure_ascii=False, indent=2) + "\n"
        result.update(package=data, definition=hashlib.sha256(data.encode()).hexdigest())


def proposal(tool, row, suggestion, categories, policy, budget, *, hints=None):
    rid = row["id"]
    category_id = row["category"]
    req = dict(mode="replay", version=1, samples=[row["sample"]])
    # Model output cannot supply a description or authorize a category.
    if not category_id or row["conflict"] or suggestion and suggestion.get("category_id") not in (category_id, None):
        return None
    choice, proof = decide(policy, row["sample"], hints)
    check(choice["category"] == category_id and row["class_proof"] == proof)
    if choice["tags"]:
        req["tags"] = choice["tags"]
    req["category_id"] = category_id
    if hints and hints.get("description"):
        req["description"] = hints["description"]
    result = cli(tool, req, budget)
    if result["status"] != "ready" or result["id"] != rid:
        return None
    apply_icon(result, hints)
    verify_decision(policy, row["sample"], parse(result["package"]), proof, hints)
    result["class_proof"] = proof
    result["origin"] = description_origin(row["sample"], hints)
    result["category_source"] = choice["rule"]
    result["media"] = row.get("media", [])
    if "observation" in row:
        result.update(observation=row["observation"], stars=row["candidate"].get("stars"))
    return result


def verify_evidence(result, expected):
    if result["status"] == "deferred":
        raise CandidateDeferred("upstream read incomplete; check DNS and HTTP diagnostics")
    check(result["status"] == "ready", "candidate no longer ready")
    check(result["definition"] == expected["definition"], "package definition changed")
    if result["evidence"] != expected["evidence"]:
        raise CandidateDeferred("upstream release evidence changed")


def warn_deferred(plan, exc):
    message = f"Repository {plan['name']} ({plan['id']}): {exc}"
    print("::warning title=Candidate deferred::" + message)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as summary:
        print("- Deferred", message, file=summary)


def description_origin(sample, hints):
    if hints and hints.get("description") and hints["description"] != sample.get("description"):
        return "issue"
    return "upstream"


def verify_candidate(tool, plan, p, name, budget, policy):
    hints = plan.get("suggestions", {})
    check(not hints or "issue" in plan, "unexpected issue suggestions")
    candidate = p.copy()
    check(candidate.pop("icon_url", None) == hints.get("icon"), "unapproved icon")
    request = dict(version=1, mode="verify", repositories=[name], candidate=candidate, category_id=p["category_id"])
    if p.get("tags"):
        request["tags"] = p["tags"]
    if hints.get("description"):
        request["description"] = hints["description"]
    result = cli(tool, request, budget)
    if result["status"] == "ready":
        apply_icon(result, hints)
    verify_evidence(result, plan)
    check(result["package"] == plan["package"], "package content changed")
    verify_decision(policy, result["sample"], p, plan["class_proof"], hints)
    check(plan["origin"] == description_origin(result["sample"], hints), "description origin changed")
    return result


def recheck(tool, plan, old_file, budget):
    data = plan["package"].encode()
    p = parse(data)
    repo = p["repository"]
    name = repo["owner"]+"/"+repo["name"]
    rel = "packages/"+name.lower()+".json"
    check(re.fullmatch(PACKAGE, rel) and rel == plan["path"] and not Path(rel).exists()
          and len(data) <= 256*1024 and hashlib.sha256(data).hexdigest() == plan["definition"]
          and repo["id"] == plan["id"] and plan["name"] == name)
    policy = load()
    cfg = policy["discovery"]
    result = verify_candidate(tool, plan, p, name, budget, policy)
    check(result["sample"]["license"] in cfg["licenses"] and plan["id"] not in cfg["excluded"]
          and result["reviews"] == plan["reviews"], "unapproved suggestion")
    # Keep the inspection timestamp paired with its counters. Definition and
    # four-release evidence were independently rechecked above.
    if "observation" not in plan:
        plan["sample"] = result["sample"]
    plan["uncovered"] = result.get("uncovered", [])
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        tree = tmp/"source"
        copy_source(tree)
        target = tree/rel
        target.parent.mkdir(exist_ok=True)
        check(target.resolve().is_relative_to(tree.resolve()) and not target.is_symlink())
        with target.open("xb") as f:
            f.write(data)
        budget.charge(0)
        check(budget.left > 10 and budget.cooldown <= time.time())
        report, delta = run_cli(tool, tree, old_file, tmp, git("rev-parse", "HEAD"), True, None, budget,
                                candidate_id=p["id"])
        check(delta["definitions"] == [p["id"]] and not delta["removed"],
              "trial must change only the candidate definition and remove no packages")
        check(report["bytes"] <= LIMIT, "trial catalog exceeds size limit")
        return report


def finalize(tmp, policy):
    guard()
    tool = acquire(tmp, parse(LOCK.read_bytes()))
    sha, previous, old = snapshot(tmp)
    request = parse((WORK/"input.json").read_bytes())
    state = parse((WORK/STATE).read_bytes())
    check(request["identity"] == binding(git("rev-parse", "HEAD"), old)
          and state["catalog_sha"] == sha and state["snapshot"] == digest(previous))
    suggestions = TEMP/"suggestions.json"
    model = parse(suggestions.read_bytes()) if suggestions.exists() and policy["ai"]["enabled"] else {}
    state["cache"] = model.pop("cache", state.get("cache", {}))
    answers = model.pop("suggestions", {})
    model.setdefault("calls", 0)
    model.setdefault("reserved_micros", 0)
    budget = Budget(request["left"], request["deadline"])
    budget.cooldown = state["cooldown"]
    plans = []
    deferred = set()
    decisions = {d["id"]: d for d in state.pop("decisions", [])}
    for row in request["rows"]:
        decision = decisions[row["id"]]
        try:
            plan = proposal(tool, row, answers.get(row["id"]), old["categories"], policy, budget)
            if not plan:
                decision["reason"] = "manual"
                continue
            plan["aggregate"] = recheck(tool, plan, previous, budget)
            decision["reason"] = "verified"
            plans.append(plan)
        except CandidateDeferred as exc:
            warn_deferred(row, exc)
            decision["reason"] = str(exc)
            deferred.add(row["id"])
        except (ValueError, KeyError, TypeError, subprocess.SubprocessError, OSError) as exc:
            print("Verification deferred", row["id"], type(exc).__name__)
            decision["reason"] = "verification deferred"
            request["counts"]["incomplete"] = request["counts"].get("incomplete", 0) + 1
            if isinstance(exc, (subprocess.SubprocessError, OSError)):
                break
        finally:
            state["cooldown"] = max(state["cooldown"], budget.cooldown)
            save(WORK/STATE, state, STATE_LIMIT)
    history = state.get("history", {})
    slots = remaining(policy["submission"], history, int(time.time()))
    request["counts"].update(verified=len(plans), submitted=0)
    if deferred:
        request["counts"]["recheck_deferred"] = len(deferred)
        if not plans:
            request["counts"]["incomplete"] = request["counts"].get("incomplete", 0) + 1
    if plans and (not slots or budget.left <= SUBMISSION_RESERVE or not budget.cooldown <= time.time() < budget.deadline):
        request["counts"]["incomplete"] = request["counts"].get("incomplete", 0) + 1
    rotating = not policy["submission"]["test_ids"]
    if rotating and request["rows"] and not request["counts"].get("incomplete"):
        for item in state["queue"]:
            if item["id"] in deferred:
                defer(item, state["timestamp"], budget.cooldown)
        evaluated(state, (row["id"] for row in request["rows"] if row["id"] not in deferred), state["timestamp"])
    pool = []
    if policy["quality"]["mode"] == "active" and plans and not request["counts"].get("incomplete"):
        ranked = select(plans, policy, history, state["timestamp"], old, slots)
        candidates = {r["id"]: r["candidate"] for r in request["rows"]}
        for entry in plans:
            rid = entry["id"]
            if rotating:
                reschedule(state, entry, candidates[rid], state["timestamp"], policy["quality"])
            decisions[rid].update(reason=entry["selection"], quality=entry["quality"],
                                  comparison=entry["comparison"], original_rank=entry["original_rank"],
                                  rank=entry["rank"])
        pool = [entry for entry in plans if entry["selection"] != "selected"]
        plans = ranked
    if request["counts"].get("incomplete"):
        request["counts"]["blocked"] = len(plans)
        for plan in plans:
            decisions[plan["id"]]["reason"] = "batch incomplete"
        pool.extend(plans)
        plans = []
    request["counts"].update(scoreable=sum(p.get("quality", {}).get("total") is not None for p in plans + pool),
                             selected=len(plans))
    report = dict(identity=request["identity"], catalog_sha=sha, counts=request["counts"],
                  pool=pool, observed=state["timestamp"], revision=old["revision"],
                  model=model, remaining=budget.left, cursor=state["cursor"], plans=plans,
                  deadline=budget.deadline, slots=slots, requests=470-budget.left,
                  cooldown=state["cooldown"], decisions=list(decisions.values()))
    if not request["counts"].get("incomplete") and not request["counts"].get("cooldown"):
        state["last_success"] = state["timestamp"]
    save_report(report)
    save(WORK/STATE, state, STATE_LIMIT)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as f:
        print("## Discovery", file=f)
        print("Revision", old["revision"], "Candidates", len(plans), "Cursor", state["cursor"],
              "Remaining", budget.left, "Cooldown", state["cooldown"], file=f)
        print(encode(request["counts"]), encode(model), file=f)
        print("Slots", slots, "requests", report["requests"], "snapshot", sha, file=f)
        for item in plans + pool:
            if "quality" in item:
                q = item["quality"]
                print("-", item["id"], item["original_rank"], "->", item["rank"],
                      q["grade"], q["interval"], q["parts"], "missing", q["missing"],
                      "additional", item["comparison"]["additional"], file=f)
        for item in decisions.values():
            result = item.get("classification", {})
            if "confidence" in result:
                print("-", item["id"], item["reason"], "classification", result["confidence"],
                      result["category"] or result["suggestion"] or "manual", file=f)
            else:
                print("-", item["id"], item["reason"], file=f)
        for plan in plans:
            print("-", plan["id"], plan["name"], plan["definition"], plan["aggregate"]["bytes"], file=f)
    with open(os.environ["GITHUB_OUTPUT"], "a") as f:
        test = os.environ["GITHUB_WORKFLOW_REF"].endswith("/test-submission.yml@refs/heads/master")
        ready = ((test or os.environ["GITHUB_EVENT_NAME"] == "schedule")
                 and bool(plans) and slots >= len(plans) and not policy["submission"]["dry_run"]
                 and bool(policy["submission"]["test_ids"]) == test and not request["counts"].get("incomplete")
                 and budget.cooldown <= time.time() < budget.deadline and budget.left > SUBMISSION_RESERVE)
        print("ready="+str(ready).lower(), file=f)
        if reporting(policy):
            print("compare=true", file=f)


def check_batch():
    """Run after uploading both artifacts so an incomplete batch stays inspectable."""
    report = parse((WORK/REPORT).read_bytes())
    counts = report["counts"]
    if counts.get("incomplete_pages"):
        reason = "Search page incomplete. Check the Discover step for DNS, HTTP and retry diagnostics."
    elif counts.get("cooldown") or counts.get("incomplete") and report["cooldown"] > report["observed"]:
        reason = "Discovery interrupted by API cooldown. Respect the recorded retry time."
    elif counts.get("incomplete"):
        reason = "Scan or verification incomplete. Check discovery-report and the remaining request budget."
    else:
        return
    message = f"{reason} No submission. Remaining requests: {report['remaining']}, cooldown: {report['cooldown']}."
    print("::error title=Discovery incomplete::" + message)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as summary:
        print("## Discovery incomplete", message, sep="\n\n", file=summary)
    raise SystemExit(1)


if __name__ == "__main__":
    if sys.argv[1] == "status":
        check_batch()
        sys.exit(0)
    WORK.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as dest:
        {"scan": scan, "finalize": finalize}[sys.argv[1]](Path(dest), load())
