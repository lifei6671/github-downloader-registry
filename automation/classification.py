"""Deterministic market classification. Only repository metadata is evidence."""
from collections import defaultdict
from functools import lru_cache
import hashlib
import json
import re
from policy import check


# Inflect only the task vocabulary. Keep input offsets so evidence quotes the
# upstream text verbatim, including punctuation, case and Chinese characters.
INFLECTIONS = {
    "sync": r"sync(?:s|ing|ed)?|synchroni[sz](?:e[sd]?|ing|ation)",
    "search": r"search(?:es|ing|ed)?",
    "find": r"find(?:s|ing)?",
    "render": r"render(?:s|ing|ed)?",
    "view": r"view(?:s|ing|ed)?",
    "send": r"send(?:s|ing)?",
    "control": r"control(?:s|ling|led)?",
    "directory": r"director(?:y|ies)",
}
PLURALS = {"file", "folder", "device", "phone", "editor", "manager", "player",
           "viewer", "downloader", "processor", "server", "emulator", "finder"}
SEPARATOR = r"[\s_.‐‑–-]+"
NON_PRODUCT = re.compile(
    r"\b(?:sdk|bindings?|libraries|library|plugins?|extensions?|themes?|tutorials?|"
    r"documentation|benchmarks?|add[- ]ons?|integration for)\b"
    r"|插件|扩展程序|开发包|教程", re.I)
NEGATED_USE = re.compile(
    r"\b(?:not|cannot|can't|without|no(?: longer)?)\s+"
    r"(?:(?:a|an|the|supports?|for|designed|intended|built|to|automatic|automated|real-time)\s+)*$"
    r"|(?:不支持|并非|不是|不含|不能)\s*(?:自动|实时|双向)?\s*$", re.I)
DENIED_FEATURE = re.compile(
    r"\s+(?:(?:is\s+)?(?:not\s+|no longer\s+)|isn['’]t\s+)"
    r"(?:(?:yet|currently|officially|fully)\s+)?(?:supported|available|implemented|a\s+feature)\b"
    r"|\s+(?:is\s+)?(?:unsupported|unavailable|unimplemented)\b"
    r"|\s*(?:(?:暂|尚|暂时|目前)?不支持|不受支持|不可用|尚未实现)(?=$|[\s。，、！？,.!?])", re.I)


@lru_cache(maxsize=256)
def phrase_pattern(phrase):
    parts = []
    for word in phrase.split("-"):
        if word in INFLECTIONS:
            parts.append("(?:" + INFLECTIONS[word] + ")")
        else:
            parts.append(re.escape(word) + ("s?" if word in PLURALS else ""))
    if phrase == "alternative-to-find":
        parts[-1] = r"['‘\x60]?find['’\x60]?"
    pattern = SEPARATOR.join(parts)
    if phrase.isascii():
        pattern = r"(?<![a-z0-9])" + pattern + r"(?![a-z0-9])"
    return re.compile(pattern, re.I)


def phrases(cfg, text):
    # Prefer the longest non-overlapping phrase, retaining only the matched excerpt.
    matches = []
    for phrase, concept in cfg["phrases"].items():
        for hit in phrase_pattern(phrase).finditer(text):
            matches.append((hit.start(), hit.end(), concept))
    used, excerpts, negated = [], {}, False
    for start, end, concept in sorted(matches, key=lambda x: (x[0]-x[1], x[0], x[2])):
        if any(a < end and b > start for a, b in used):
            continue
        used.append((start, end))
        # Check each occurrence, even when scoring already used this concept.
        if NEGATED_USE.search(text, 0, start) or DENIED_FEATURE.match(text, end):
            negated = True
        excerpts.setdefault(concept, text[start:end])
    return excerpts.items(), negated


# Comparisons to other tools and broad product descriptions can help a reviewer
# but are never scoring evidence, even when the surrounding topics agree.
REVIEW_HINTS = (
    ("file-viewer", {"cli", "syntax-highlighting"}, re.compile(r"\bcat(?:\(1\))? clone\b", re.I)),
    ("directory-listing", {"files", "ls"}, re.compile(r"\balternative to ls\b", re.I)),
    ("desktop-utilities", {"desktop", "windows"}, re.compile(r"\bcollection of utilities\b", re.I)),
    ("video-player", {"video", "watch"}, re.compile(r"\bstreaming front[- ]end\b", re.I)),
)


def suggestion(cfg, topics, description, evidence):
    options = {item["category"] for item in evidence if item["source"] in ("name", "description")}
    for concept, required, pattern in REVIEW_HINTS:
        if required <= topics and (hit := pattern.search(description)):
            category = cfg["purpose_categories"][concept]
            options.add(category)
            evidence.append(dict(category=category, source="hint", concept=concept,
                                 phrase=hit.group(), topics=sorted(required), points=0))
    return next(iter(options)) if len(options) == 1 else None


def classify(cfg, repository, reviewed=None):
    if reviewed is not None:
        return dict(rule="P0", category=reviewed.get("category_id"),
                    tags=reviewed.get("tags", []), reason="reviewed", confidence="reviewed", suggestion=None, score=None, evidence=[])
    topics = sorted({value.strip().lower() for value in repository.get("topics", [])})
    scores = defaultdict(int)
    sources = defaultdict(set)
    strong, evidence = set(), []
    purposes = defaultdict(set)

    def record(category, source, concept, phrase, points):
        scores[category] += points
        sources[category].add(source)
        evidence.append(dict(category=category, source=source, concept=concept,
                             phrase=phrase, points=points))

    # Only the description can unlock a corroborating topic group. A group
    # contributes once per category and its topics cannot also earn weak points.
    text = repository.get("description") or ""
    description, negated = phrases(cfg, text)
    topic_set = set(topics)
    corroborated = {}
    used_topics = set()
    for concept, _ in description:
        category = cfg["purpose_categories"][concept]
        for group in cfg["corroboration"].get(concept, []):
            if set(group.split()) <= topic_set:
                corroborated.setdefault(category, (concept, group))
                used_topics.update(group.split())
                break

    for topic in topics:
        if topic in cfg["strong"]:
            category = cfg["strong"][topic]
            concept = cfg["synonyms"].get(topic, topic)
            points = 0 if category in strong else 8
            strong.add(category)
            purposes[category].add(concept)
            record(category, "topic", concept, topic, points)
        elif topic in cfg["weak"] and topic not in used_topics:
            category = cfg["weak"][topic]
            weak = sum(x["points"] for x in evidence
                       if x["category"] == category and x["source"] == "weak")
            record(category, "weak", topic, topic, int(weak < 2))

    for category, (concept, group) in corroborated.items():
        if category not in strong:
            record(category, "corroboration", concept, group, 3)

    name = repository.get("name", "").split("/")[-1]
    name_hits, _ = phrases(cfg, name)
    for source, hits, cap in (("name", name_hits, 3), ("description", description, 6)):
        granted = defaultdict(int)
        for concept, phrase in hits:
            category = cfg["purpose_categories"][concept]
            points = min(3, cap - granted[category])
            granted[category] += points
            record(category, source, concept, phrase, points)
            purposes[category].add(concept)

    reason = "conflict" if len(strong) > 1 else "insufficient"
    chosen = next(iter(strong)) if len(strong) == 1 else None
    ranking = sorted(scores, key=lambda c: (-scores[c], c))
    first = ranking[0] if ranking else None
    runner = ranking[1] if len(ranking) > 1 else None
    best = scores.get(first, 0)
    gap = best - scores.get(runner, 0)
    if chosen and any(c != chosen and sources[c] & {"name", "description"} for c in scores):
        chosen, reason = None, "conflict"
    rule = "P1" if chosen else "manual"
    if not strong and corroborated and any(
            c != first and sources[c] & {"name", "description"} for c in scores):
        reason = "conflict"
    if (not strong and reason != "conflict" and first and best >= cfg["threshold"]
            and gap >= cfg["margin"] and len(sources[first]) >= cfg["sources"]):
        chosen, rule = first, "P2"
    # Negation applies to a task, not unrelated phrases such as "without ads".
    if reason != "conflict" and (
            negated or NON_PRODUCT.search(re.sub(SEPARATOR, " ", name)) or NON_PRODUCT.search(text)):
        chosen, reason, rule = None, "context", "manual"
    tags = sorted(purposes[chosen]) if chosen else []
    if chosen and "cli" in topics:
        tags.append("cli")
    if len(tags) > 16:
        chosen, reason, rule, tags = None, "tag_limit", "manual", []
    recommended = None
    if not chosen and reason == "insufficient":
        recommended = suggestion(cfg, topic_set, repository.get("description") or "", evidence)
    confidence = {"P1": "high", "P2": "corroborated"}.get(rule, "medium" if recommended else "low")
    return dict(rule=rule, category=chosen, tags=sorted(tags),
                confidence=confidence, suggestion=recommended,
                score=best, first=first, runner=runner, margin=gap, scores=dict(scores),
                reason="selected" if chosen else reason, evidence=evidence)


def metadata(sample):
    return dict(name=sample.get("repository", {}).get("name", ""),
                description=sample.get("description", ""), topics=sorted(set(sample.get("topics", []))))


def decide(policy, sample, hints=None):
    """All trusted entry points use this decision, including after re-fetching metadata."""
    from candidates import category
    cfg = policy["classification"]
    inputs = metadata(sample)
    if cfg["mode"] == "active":
        decision = classify(cfg, inputs)
    else:
        legacy = category(policy["discovery"], inputs["topics"])
        decision = dict(category=legacy, rule="topic", tags=[])
    # Classify only the upstream text. An Issue can fill an evidence gap,
    # never resolve conflicting signals or create tags.
    if hints and hints.get("category") and decision.get("reason") == "insufficient":
        # With no strong topic, even a tie between two qualified purposes
        # is reported as insufficient. A submitter cannot break that tie.
        purposes = {e["category"] for e in decision["evidence"] if e["source"] in ("name", "description")}
        if len(purposes) > 1 and decision["margin"] < cfg["margin"]:
            decision = dict(decision, reason="conflict")
        else:
            decision = dict(decision, category=hints["category"], rule="issue")
    evidence = [inputs, decision]
    if hints:
        evidence.append(hints)
    encoded = json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode()
    return decision, hashlib.sha256(encoded).hexdigest()


def verify_decision(policy, sample, package, proof, hints=None):
    decision, expected = decide(policy, sample, hints)
    hints = hints or {}
    check(decision["category"] and decision["category"] == package["category_id"]
          and decision["tags"] == package.get("tags", [])
          and (hints.get("description") or sample.get("description", "")) == package.get("description", "")
          and hints.get("icon") == package.get("icon_url")
          and proof == expected, "classification or upstream text changed")
