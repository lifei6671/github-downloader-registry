"""Bounded topic rotation. Never write to the maintained tree."""
from datetime import datetime, timezone
import re
import subprocess

from policy import check

ORDERS = ("stars", "created", "updated")
PAGES = 2
LIMIT = 100
DAY = 86400
HOUR = DAY // 24
REPO_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}")
QUEUE_LIMIT = 1500


def day(ts):
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()


def query(config, cursor, now):
    topics = config["topics"]
    turn, slot = divmod(cursor, len(topics))
    order = ORDERS[turn % len(ORDERS)]
    item = dict(version=1, mode="search", topic=topics[slot], order=order,
                page=1 + turn // len(ORDERS) % PAGES)
    if order == "created":
        item["since"] = day(now - config["new_repo_days"] * DAY)
    return item


def category(config, topics):
    options = {config["categories"][key] for key in topics if key in config["categories"]}
    return next(iter(options)) if len(options) == 1 else None


def meets_star_minimum(cfg, stars):
    return type(stars) is int and stars >= cfg["star_reference"]


def confirmed_repository(budget, name, rid, cfg):
    """Confirm the upstream identity and current Star count independently of the search snapshot."""
    try:
        repo = budget.get("repos/" + name)
    except (ValueError, subprocess.TimeoutExpired):
        return None
    if (isinstance(repo, dict) and type(repo.get("id")) is int and str(repo["id"]) == rid
            and isinstance(repo.get("full_name"), str) and repo["full_name"].lower() == name.lower()
            and meets_star_minimum(cfg, repo.get("stargazers_count"))):
        return repo
    return None


def prioritize(config, candidate, classifier=None):
    topics = candidate.get("topics", [])
    chosen = category(config, topics)
    if classifier and classifier["mode"] == "active":
        from classification import classify
        chosen = classify(classifier, candidate)["category"]
    return ("due" not in candidate, bool(chosen), candidate.get("matched", False),
            candidate.get("complete", False), candidate.get("updated", ""), -int(candidate["id"]))


def rotate(config, state, search, blocked, counts, now, classifier=None, fair=False, single_slot=False):
    def qualified(item):
        if meets_star_minimum(config, item.get("stars")):
            return True
        counts["stars"] += 1
        return False

    queue = {x["id"]: x for x in state.get("queue", []) if x["id"] not in blocked and qualified(x)}
    # Preserve results from completed pages even if the next request fails.
    state["queue"] = list(queue.values())
    state["evaluated"] = {k: due for k, due in state.get("evaluated", {}).items() if due > now}
    cursor = state.get("cursor", 0)
    visited = {}
    for _ in range(min(config["max_search_pages_per_run"], len(config["topics"]) * PAGES)):
        if len(queue) + LIMIT > QUEUE_LIMIT:
            break
        request = query(config, cursor, now)
        topic = request["topic"]
        if visited.get(topic, 0) >= PAGES:
            break
        report = search(request)
        if report.get("partial"):
            counts["incomplete_pages"] += 1
            break
        visited[topic] = visited.get(topic, 0) + 1
        for x in report.get("search", []):
            counts["searched"] += 1
            key = x["id"]
            check(key.isdecimal() and REPO_NAME.fullmatch(x["name"]))
            if key in blocked or key in config["excluded"]:
                counts["excluded"] += 1
            elif not qualified(x):
                # A fresh result supersedes a previously eligible queued retry.
                if key in queue:
                    state["queue"].remove(queue.pop(key))
            elif key in queue or key in state["evaluated"]:
                counts["duplicate"] += 1
            elif x.get("license") not in config["licenses"]:
                counts["license"] += 1
            else:
                queue[key] = x
                state["queue"].append(x)
        cursor = (cursor + 1) % (PAGES * len(ORDERS) * len(config["topics"]))
        state["cursor"] = cursor
        if report.get("cooldown"):
            break
    state["queue"] = sorted(queue.values(), key=lambda x: prioritize(config, x, classifier), reverse=True)
    due = [x for x in state["queue"] if x.get("due", 0) <= now]
    if fair and due:
        for x in state["queue"]:
            x.setdefault("first_seen", now)
        oldest = min(due, key=lambda item: (item.get("due", item["first_seen"]), int(item["id"])))
        due.remove(oldest)
        due.insert(0, oldest)
    # Keep the leading discovery slot, but give the oldest overdue retry
    # a place in the daily batch even when new pages keep filling the queue.
    retry = min((item for item in due if "due" in item),
                key=lambda item: (item["due"], int(item["id"])), default=None)
    # With one slot, a successful first inspection ends the batch. After one
    # full day overdue, inspect the retry first. Another deferral uses no slot.
    if retry is not None:
        position = 0 if single_slot and now - retry["due"] >= DAY else 1
        if retry not in due[:position + 1]:
            due.remove(retry)
            due.insert(position, retry)
    return due[:config["max_candidates_per_run"]]


def defer(item, now, cooldown):
    # A disappeared repository can stay unavailable across daily runs.
    delay = min(7 * DAY, item["backoff"] * 2 if "backoff" in item else HOUR)
    item.update(backoff=delay, due=max(now + delay, cooldown))


def evaluated(state, ids, now):
    ids = set(ids)
    state["queue"] = [item for item in state["queue"] if item["id"] not in ids]
    state["evaluated"].update(dict.fromkeys(ids, now + DAY))


def eligible(policy, rid, now, history):
    cfg = policy["discovery"]
    if rid in cfg["excluded"]:
        return "excluded"
    if rid in history["known"]:
        return "already registered"
    matching = [pr for pr in history["records"].values() if rid in pr["ids"]]
    if any(pr["open"] for pr in matching):
        return "open"
    for pr in matching:
        if pr["merged"]:
            return "merged or removed"
        if pr["rejected"]:
            return "rejected"
        if now < pr["closed"] + policy["submission"]["retry_after_days"] * DAY:
            return "cooldown"
    return "eligible"


def remaining(cfg, history, now, *, issue=False):
    if not history.get("complete"):
        return 0
    bot = [p for p in history["records"].values() if p["bot"]]
    opened = sum(p["open"] for p in bot)
    today = day(now)
    created = sum(day(p["created"]) == today and bool(p.get("issue")) == issue for p in bot)
    daily = cfg["max_issue_prs_per_utc_day" if issue else "max_new_prs_per_utc_day"]
    return max(0, min(cfg["max_open_bot_prs"] - opened, daily - created))


class QuotaFull(ValueError):
    """An eligible request must wait for an available PR slot."""


def enforce_active(policy, rid, history, now, *, issue=False):
    check(history["complete"] and eligible(policy, rid, now, history) == "eligible",
          "candidate no longer eligible")
    if not remaining(policy["submission"], history, now, issue=issue):
        raise QuotaFull("no submission slots")
