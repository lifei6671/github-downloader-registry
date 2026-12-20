"""Join offline discovery artifacts and human labels. Never modify classification policy."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

from policy import check, dictionary, parse


def feedback(reports, reviews):
    categories = dictionary()["categories"]
    latest = {}
    for report in reports:
        for item in report["decisions"]:
            rid = item["id"]
            if rid not in reviews or "metadata" not in item:
                continue
            if rid not in latest or report["observed"] > latest[rid][0]:
                latest[rid] = (report["observed"], report["identity"]["policy"], item)
    check(latest.keys() == reviews.keys() and reviews, "missing classification report or review")
    check(len({policy for _, policy, _ in latest.values()}) == 1, "mixed discovery policies")
    counts, terms = Counter(), Counter()
    records = []
    for rid, (observed, policy, item) in sorted(latest.items()):
        review = reviews[rid]
        expected = review["category_id"]
        check(expected in categories, "unknown reviewed category")
        decision = item.get("shadow") or item["classification"]
        source = item["metadata"]
        category = decision["category"]
        suggestion = decision["suggestion"]
        if category:
            status = "correct" if category == expected else "wrong"
        elif suggestion:
            status = "suggested" if suggestion == expected else "wrong_suggestion"
        else:
            status = "unresolved"
        counts[status] += 1
        used, matched = set(), set()
        for evidence in decision["evidence"]:
            if evidence["source"] in ("topic", "weak", "corroboration"):
                used.update(evidence["phrase"].split())
            else:
                used.update(evidence.get("topics", []))
                matched.add(evidence["phrase"].casefold())
        unused = sorted(set(source["topics"]) - used)
        missing = review.get("phrases", [])
        check(isinstance(missing, list) and all(isinstance(p, str) and p.strip()
              and p in source["description"] for p in missing), "phrase must quote original description")
        records.append(dict(id=rid, observed=observed, policy=policy, metadata=source,
                            decision=decision, reviewed=expected, status=status,
                            unused_topics=unused, review_phrases=missing))
        if status != "correct":
            for kind, values in (("unused_topic", unused), ("matched_phrase", matched),
                                 ("review_phrase", {p.casefold() for p in missing})):
                terms.update((expected, kind, value) for value in values)
    candidates = [dict(category_id=category, kind=kind, term=term, count=count)
                  for (category, kind, term), count in sorted(terms.items(), key=lambda p: (-p[1], p[0]))]
    return dict(counts=dict(counts), records=records, candidates=candidates)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reviews", type=Path)
    parser.add_argument("reports", type=Path, nargs="+")
    args = parser.parse_args()
    result = feedback((parse(p.read_bytes()) for p in args.reports), parse(args.reviews.read_bytes()))
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
