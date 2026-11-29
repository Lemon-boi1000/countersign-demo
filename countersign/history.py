"""Money history: a fingerprint of how each release handles money, kept release after release.

A single pull request can look harmless while the money slowly drifts over many releases: a
fee rounding up by a paisa here, a cap changed there. The money history catches that.

For each release (run it after every merge to main), Countersign replays the same kind of
payments through the released code and saves a small "money fingerprint":
  - totals: how many payments, how much was asked, how much went out
  - ratios: how much goes out compared with what was asked (out ÷ asked), which stays
    comparable from week to week even when the payments themselves change
  - per app: the same numbers for each app that calls the API

`compare` puts the newest fingerprint next to the previous one and flags any app whose
out ÷ asked ratio moved by more than the threshold (default 0.5%).

Usage:
  python -m countersign.history record --repo . --release v1.4 --history history/money.jsonl
  python -m countersign.history compare --history history/money.jsonl [--threshold 0.005]
"""

import argparse
import json
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

from countersign.audit import evidence
from countersign.check_money import send
from countersign.common import (
    inr_short, load_config, load_handler, paint, read_gateway_log, read_refunds, request_builder,
)


def _summary(asked: list[int], out: list[int | None]) -> dict:
    sent = [o for o in out if o is not None]
    pairs = [(a, o) for a, o in zip(asked, out) if o is not None and a]
    ratios = [o / a for a, o in pairs]
    return {
        "payments": len(asked),
        "turned_away": len(out) - len(sent),
        "asked_paise": sum(asked),
        "out_paise": sum(sent),
        "out_over_asked": round(sum(o for _, o in pairs) / sum(a for a, _ in pairs), 6) if pairs else None,
        "median_ratio": round(statistics.median(ratios), 6) if ratios else None,
        "exactly_as_asked": round(sum(1 for a, o in pairs if a == o) / len(pairs), 6) if pairs else None,
        "largest_out_paise": max(sent) if sent else None,
    }


def fingerprint(repo: Path, release: str, commit: str | None = None) -> dict:
    """Replay the repo's replay data through the code as it is in `repo`, and summarise the money."""
    repo = Path(repo)
    config = load_config(repo)
    money = config["money"]
    handler = load_handler(repo, config["handler"])
    rows = read_refunds(repo / config["replay_data"], money)
    ledger = {row["id"]: row["asked"] for row in rows}
    log = {e["caller"]: e for e in read_gateway_log(repo / config["gateway_log"])}
    build = {c: request_builder(e, repo, config, ledger) for c, e in log.items()}

    outs = [send(handler, build[row["caller"]](row), money["result_amount"]) for row in rows]
    by_app = {}
    for row, out in zip(rows, outs):
        app = by_app.setdefault(log[row["caller"]]["name"], {"asked": [], "out": []})
        app["asked"].append(row["asked"])
        app["out"].append(out)

    return {
        "release": release,
        "commit": commit,
        "recorded_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "api": config.get("api_name"),
        "data_label": config.get("data_label"),
        "overall": _summary([r["asked"] for r in rows], outs),
        "by_app": {name: _summary(v["asked"], v["out"]) for name, v in sorted(by_app.items())},
        "evidence": evidence(repo, config),
    }


def read_history(path: Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def record(history: Path, fp: dict) -> None:
    Path(history).parent.mkdir(parents=True, exist_ok=True)
    with Path(history).open("a") as f:
        f.write(json.dumps(fp, ensure_ascii=False) + "\n")


def compare(old: dict, new: dict, threshold: float = 0.005) -> dict:
    """Which apps' out ÷ asked ratio moved by more than `threshold` (0.005 = 0.5%) between releases."""
    drift = []
    for name in sorted(set(old["by_app"]) | set(new["by_app"])):
        before, after = old["by_app"].get(name), new["by_app"].get(name)
        if not before or not after:
            drift.append({"app": name, "change": "new app" if not before else "app gone"})
            continue
        r0, r1 = before["out_over_asked"], after["out_over_asked"]
        if r0 and r1 is not None and abs(r1 / r0 - 1) > threshold:
            drift.append({"app": name, "before": r0, "after": r1, "change_pct": round((r1 / r0 - 1) * 100, 2)})
        if after["turned_away"] > before["turned_away"]:
            drift.append({"app": name, "change": f"{after['turned_away'] - before['turned_away']} more payments turned away"})
    return {"from": old["release"], "to": new["release"], "threshold": threshold, "drift": drift}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("record", help="save the money fingerprint of the code in --repo")
    r.add_argument("--repo", default=".", type=Path)
    r.add_argument("--release", required=True)
    r.add_argument("--commit")
    r.add_argument("--history", required=True, type=Path)
    c = sub.add_parser("compare", help="compare the newest release with the one before")
    c.add_argument("--history", required=True, type=Path)
    c.add_argument("--threshold", type=float, default=0.005)
    args = parser.parse_args()

    if args.command == "record":
        fp = fingerprint(args.repo, args.release, args.commit)
        record(args.history, fp)
        o = fp["overall"]
        print(paint(f"Money fingerprint saved for {fp['release']}", "green"))
        print(f"  {o['payments']:,} payments · asked {inr_short(o['asked_paise'])} · "
              f"sent {inr_short(o['out_paise'])} · out ÷ asked {o['out_over_asked']}")
        return 0

    history = read_history(args.history)
    if len(history) < 2:
        print("Need at least two releases in the history to compare.")
        return 0
    result = compare(history[-2], history[-1], args.threshold)
    print(paint(f"Money history · {result['from']} → {result['to']}", "bold"))
    if not result["drift"]:
        print(paint(f"  ✓ No app's money moved by more than {args.threshold:.1%}", "green"))
        return 0
    for d in result["drift"]:
        if "change_pct" in d:
            print(paint(f"  ✗ {d['app']}: out ÷ asked went from {d['before']} to {d['after']} "
                        f"({d['change_pct']:+}%)", "red"))
        else:
            print(paint(f"  ✗ {d['app']}: {d['change']}", "red"))
    return 1


if __name__ == "__main__":
    sys.exit(main())
