"""Offline migration audit. This development set is excluded from blind acceptance."""
import json
from pathlib import Path
import sys
from classification import classify
from policy import load, parse, check


def compare():
    root = Path(__file__).parent / "testdata"
    reviewed = parse((root / "market_reviewed.json").read_bytes())
    samples = parse((root / "market_samples.json").read_bytes())
    cfg = load()["classification"]
    check(len(samples) == len(reviewed) and {x["id"] for x in samples} == reviewed.keys())
    # Keep the reference labels and repository IDs outside the prediction input.
    predictions = [classify(cfg, {k: sample[k] for k in ("name", "description", "topics")})
                   for sample in samples]
    for sample, prediction in zip(samples, predictions):
        answer = reviewed[sample["id"]]
        result = classify(cfg, sample, answer)
        expected = answer["category_id"]
        actual = prediction["category"]
        yield dict(id=sample["id"], name=sample["name"], expected=expected, predicted=actual,
                   suggestion=prediction["suggestion"], confidence=prediction["confidence"],
                   tags=prediction["tags"], expected_tags=answer["tags"],
                   score=prediction["score"], margin=prediction["margin"],
                   preserved=result["category"] == expected and result["tags"] == answer["tags"],
                   result=("一致" if actual == expected else "误判" if actual else
                           "建议一致" if prediction["suggestion"] == expected else
                           "建议不符" if prediction["suggestion"] else "未决"),
                   why=prediction["reason"], rule=prediction["rule"],
                   signals=[v["phrase"] for v in prediction["evidence"]])


def metrics(rows):
    automatic = [r for r in rows if r["predicted"]]
    suggested = [r for r in rows if not r["predicted"] and r["suggestion"]]
    correct = sum(r["predicted"] == r["expected"] for r in automatic)
    agreed = sum(r["suggestion"] == r["expected"] for r in suggested)
    total = len(rows)
    check(total > 0, "no samples")
    same_tags = sum(set(r["tags"]) == set(r["expected_tags"]) for r in automatic)
    return dict(total=total, same_tags=same_tags, preserved=sum(r["preserved"] for r in rows),
                automatic=len(automatic), correct=correct, wrong=len(automatic) - correct,
                suggested=len(suggested), agreed=agreed, unresolved=total-len(automatic)-len(suggested),
                coverage=round(100 * len(automatic) / total, 1),
                accuracy=round(100 * correct / len(automatic), 1) if automatic else None,
                assisted_coverage=round(100 * (len(automatic) + len(suggested)) / total, 1))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    rows = list(compare())
    for row in rows:
        print(json.dumps(row, ensure_ascii=False))
    print(json.dumps(metrics(rows)))
