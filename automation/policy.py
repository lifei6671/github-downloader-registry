"""Strictly check the reviewed discovery policy before reading any credential."""
import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def parse(data):
    return json.loads(data, object_pairs_hook=unique)


def check(ok, message="invalid discovery policy"):
    if not ok:
        raise ValueError(message)


def validate(value, rule):
    if "const" in rule:
        check(type(value) is int and value == rule["const"])
    elif "enum" in rule:
        check(value in rule["enum"])
    elif rule["type"] == "object":
        check(type(value) is dict)
        if "properties" in rule:
            check(set(value) == set(rule["required"]))
            for name, field in rule["properties"].items():
                validate(value[name], field)
        else:
            for name, category in value.items():
                check(re.fullmatch(rule["propertyNames"]["pattern"], name))
                validate(category, rule["additionalProperties"])
    elif rule["type"] == "array":
        check(type(value) is list and rule["minItems"] <= len(value) <= rule["maxItems"])
        for item in value:
            validate(item, rule["items"])
        check(len(set(value)) == len(value))
    elif rule["type"] == "string":
        check(type(value) is str and value and re.fullmatch(rule.get("pattern", ".+"), value))
    elif rule["type"] == "integer":
        check(type(value) is int and rule["minimum"] <= value <= rule["maximum"])
    else:
        check(rule["type"] == "boolean" and type(value) is bool)


def load(path=ROOT / "automation/policy.json"):
    policy = parse(path.read_bytes())
    validate(policy, parse((ROOT / "schemas/policy.schema.json").read_bytes()))
    categories = parse((ROOT / "catalog.source.json").read_bytes())["categories"]
    check(set(policy["discovery"]["categories"].values()) <= {c["id"] for c in categories})
    ai = policy["ai"]
    check(not ai["enabled"] or 0 < ai["per_call_micros"] <= ai["budget_micros"])
    validate_classification(policy["classification"], categories)
    validate_quality(policy["quality"])
    if any(policy[key]["mode"] != "off" for key in ("classification", "quality")):
        lock = parse((ROOT / "automation/tool-version.json").read_bytes())
        check(tuple(map(int, lock["version"].split("."))) > (0, 4, 5), "upgrade discovery CLI first")
    return policy


def validate_quality(cfg):
    maxima = {"maintenance": 25, "age": 20, "downloads": 25, "cadence": 15}
    for key, target in maxima.items():
        values = cfg[key]
        order = sorted(values, key=int, reverse=key != "maintenance")
        scores = [values[k] for k in order]
        check(scores == sorted(set(scores), reverse=True) and scores[0] == target)
    check(sum(maxima.values()) + cfg["digest"] == 100)


def dictionary():
    return parse((ROOT / "automation/market_dictionary.json").read_bytes())


def validate_classification(cfg, categories):
    raw = (ROOT / "automation/market_dictionary.json").read_bytes().replace(b"\r\n", b"\n")
    check(hashlib.sha256(raw).hexdigest() == cfg["dictionary_sha256"])
    data = parse(raw)
    ids = set(data["categories"])
    purposes = set(data["purposes"])
    strong, aliases = cfg["strong"], cfg["synonyms"]
    check(len(ids) == 18 and data["version"] == cfg["version"])
    check(not purposes.intersection(data["forms"]))
    check(set(strong.values()) == ids and set(cfg["weak"].values()) <= ids)
    check(not strong.keys() & cfg["weak"].keys())
    check(aliases.keys() <= strong.keys() and not aliases.keys() & purposes)
    mapping = cfg["purpose_categories"]
    check(mapping.keys() == purposes and set(mapping.values()) == ids)
    check(all(mapping.get(aliases.get(key, key)) == cat for key, cat in strong.items()))
    # Search aliases may be broader than classification evidence. Only use reviewed
    # phrases, and require a single meaning wherever both vocabularies overlap.
    vocabulary = {key: key for key in purposes}
    for key, names in data["purposes"].items():
        for alias in names:
            check(vocabulary.setdefault(alias, key) == key)
    for terms in (aliases, cfg["phrases"]):
        for term, target in terms.items():
            check(target in purposes and vocabulary.get(term, target) == target)
            vocabulary[term] = target
    for purpose, groups in cfg["corroboration"].items():
        check(purpose in cfg["phrases"].values())
        for group in groups:
            topics = group.split()
            check(len(topics) == len(set(topics)) and not strong.keys() & set(topics))
    if cfg["mode"] == "active":
        check({c["id"] for c in categories} == ids, "classification requires migrated source")
