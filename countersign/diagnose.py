"""Name the most likely cause of wrong amounts, using the money-bug library.

The money check already knows WHICH payments come out wrong. This module looks at the shape of
each change (old amount -> new amount) and matches it against countersign/library/money_bugs.yaml,
so the report can say WHY: "paise read as rupees: every amount is 100 times too big".

It only reads numbers. It never runs the code under test, so a pull request can't influence it.
"""

from collections import Counter
from pathlib import Path

import yaml

LIBRARY = Path(__file__).resolve().parent / "library" / "money_bugs.yaml"


def load_library(path: Path = LIBRARY) -> list[dict]:
    return yaml.safe_load(Path(path).read_text())["patterns"]


def _condition_ok(pattern: dict, row: dict) -> bool:
    """`only_if: {field: currency, not: INR}` -> the row must have that column, with another value."""
    cond = pattern.get("only_if")
    if not cond:
        return True
    value = row.get(cond["field"])
    if value is None:
        return False
    if "not" in cond:
        return value != cond["not"]
    return value == cond.get("is")


def match_one(pattern: dict, before: int | None, after: int | None) -> bool:
    """Does one change (old amount -> new amount) have the shape this pattern describes?"""
    spot = pattern["spot"]
    if spot.get("turned_away"):
        return before is not None and after is None
    if before is None or after is None:
        return False
    if "ratio" in spot:
        if before == 0:
            return False
        return abs(after / before - spot["ratio"]) <= spot["ratio"] * spot.get("tolerance", 0.001)
    if spot.get("sign_flip"):
        return before != 0 and after == -before
    if spot.get("small_diff"):
        return 0 < abs(after - before) <= spot.get("max_paise", 1)
    return False  # same_diff needs all rows at once; see diagnose()


def diagnose(wrong: list[dict], patterns: list[dict] | None = None) -> dict:
    """wrong = [{"row": {...}, "before": paise or None, "after": paise or None}, ...]

    Returns the causes found, most common first, and how many wrong payments each explains.
    """
    patterns = patterns if patterns is not None else load_library()
    by_id = {p["id"]: p for p in patterns}
    labels: list[str | None] = []
    for w in wrong:
        found = None
        for p in patterns:
            if "same_diff" in p["spot"] or not _condition_ok(p, w["row"]):
                continue
            if match_one(p, w["before"], w["after"]):
                found = p["id"]
                break
        labels.append(found)

    # A fixed fee shows up as the SAME difference across most of the unexplained rows.
    leftovers = [w["after"] - w["before"] for w, label in zip(wrong, labels)
                 if label is None and w["before"] is not None and w["after"] is not None]
    for p in patterns:
        if "same_diff" in p["spot"] and leftovers:
            diff, count = Counter(leftovers).most_common(1)[0]
            if diff != 0 and count >= p["spot"].get("min_rows", 3) \
                    and count >= p["spot"].get("min_share", 0.8) * len(leftovers):
                for i, (w, label) in enumerate(zip(wrong, labels)):
                    if label is None and w["before"] is not None and w["after"] is not None \
                            and w["after"] - w["before"] == diff:
                        labels[i] = p["id"]

    counts = Counter(label for label in labels if label)
    causes = [{
        "id": pid,
        "name": by_id[pid]["name"],
        "cause": " ".join(by_id[pid]["cause"].split()),
        "fix": " ".join(by_id[pid]["fix"].split()),
        "explains": n,
        # Incidents behind a private pattern may be a customer's, so they never reach the results.
        "seen_in": [] if by_id[pid].get("private") else by_id[pid].get("seen_in", []),
    } for pid, n in counts.most_common()]
    return {"causes": causes, "unexplained": labels.count(None), "total": len(wrong)}


def headline(result: dict) -> str | None:
    """One sentence for the report, e.g. "Likely cause: Paise read as rupees (890 of 890)"."""
    if not result["causes"]:
        return None
    top = result["causes"][0]
    return f"Likely cause: {top['name']} ({top['explains']:,} of {result['total']:,} wrong). {top['cause']}"
