"""Export a demo run as site/data.js, the data behind the Countersign website (site/index.html).

Re-runs the refund replay on all three versions of the code, so the website's numbers,
example refunds and code diffs all come from the real checks, not typed in by hand.

Usage: python -m countersign.site --base <main dir> --bad <bad-change dir> --fix <fix dir>
         --review <review-limit dir> --results out/local --out site/data.js
"""

import argparse
import difflib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from countersign.check_money import rule_holds, send
from countersign.common import (
    load_config, load_handler, load_yaml, mask_order, read_gateway_log, read_refunds, request_builder,
    rule_values,
)

DIFF_FILES = ["service/refund_api.py", "service/openapi.yaml", "clients/mobile_app.py", "service/tests/test_refunds.py"]


def file_diff(old_dir: Path, new_dir: Path, path: str) -> dict | None:
    old = (old_dir / path).read_text().splitlines()
    new = (new_dir / path).read_text().splitlines()
    lines = list(difflib.unified_diff(old, new, lineterm="", n=3))[2:]  # drop the ---/+++ header
    if not lines:
        return None
    return {
        "path": path,
        "added": sum(1 for l in lines if l.startswith("+")),
        "removed": sum(1 for l in lines if l.startswith("-")),
        "lines": lines,
    }


def count_tests(code_dir: Path) -> int:
    return len(re.findall(r"^def test_", (code_dir / "service/tests/test_refunds.py").read_text(), re.M))


def replay(base: Path, head: Path, config: dict) -> dict:
    """Same replay as Check 2, but keeps every wrong refund so the website can show them."""
    rules = load_yaml(base / config["rules"])["rules"]
    old_handler = load_handler(base, config["handler"])
    new_handler = load_handler(head, config["handler"])
    refunds = read_refunds(base / config["replay_data"], config["money"])
    ledger = {row["id"]: row["asked"] for row in refunds}
    out_field = config["money"]["result_amount"]
    log = {e["caller"]: e for e in read_gateway_log(base / config["gateway_log"])}
    old_build = {c: request_builder(e, base, config, ledger) for c, e in log.items()}
    new_build = {c: request_builder(e, head, config, ledger) for c, e in log.items()}

    wrong, over, not_sent, rejected = [], 0, 0, 0
    broken_count = [0] * len(rules)
    for i, row in enumerate(refunds):
        before = send(old_handler, old_build[row["caller"]](row), out_field)
        after = send(new_handler, new_build[row["caller"]](row), out_field)
        broken, rule_ix = False, -1  # rule_ix -1: turned away
        request = new_build[row["caller"]](row)
        if after is None:
            if before is not None:
                broken = True
                rejected += 1
                not_sent += before
        else:
            values = rule_values(row, before, after)
            for n, rule in enumerate(rules):
                if not rule_holds(rule["check"], values):
                    broken, rule_ix = True, n
                    broken_count[n] += 1
                    over += after - before
                    break
        if broken:
            # [row number, masked order, caller, paid, old code sent, new code sends (None = turned away),
            #  amount the app sent, unit the app named (or None), which rule broke (-1 = turned away)]
            money = config["money"]
            wrong.append([i, mask_order(row["id"]), log[row["caller"]]["name"],
                          row["reference"], before, after,
                          request[money["request_amount"]], request.get(money["request_unit"]), rule_ix])
    return {"replayed": len(refunds), "wrong": wrong, "over_refund_paise": over, "not_sent_paise": not_sent,
            "rejected": rejected,
            "rules": [{"check": r["check"], "message": r["message"], "broken": broken_count[n]}
                      for n, r in enumerate(rules)]}


def caller_samples(base: Path, head: Path, config: dict) -> dict:
    """For each app that sends money: its first few requests under this change, next to what the
    bank really refunded for those orders. This is the evidence the website shows for its unit."""
    money = config["money"]
    refunds = read_refunds(base / config["replay_data"], money)
    ledger = {row["id"]: row["asked"] for row in refunds}
    samples = {}
    for entry in read_gateway_log(base / config["gateway_log"]):
        if "recent_requests" not in entry and entry["caller"] not in (config.get("clients_in_repo") or {}):
            continue
        build = request_builder(entry, head, config, ledger)
        mine = [row for row in refunds if row["caller"] == entry["caller"]][:5]
        # [masked order, amount sent, unit named in the request (or None), paise the bank refunded]
        samples[entry["caller"]] = [
            [mask_order(row["id"]), build(row)[money["request_amount"]], build(row).get(money["request_unit"]), row["asked"]]
            for row in mine]
    return samples


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", required=True, type=Path, help="main (before the change)")
    parser.add_argument("--bad", required=True, type=Path, help="bad-change")
    parser.add_argument("--fix", required=True, type=Path, help="fix")
    parser.add_argument("--review", required=True, type=Path, help="review-limit (the second change)")
    parser.add_argument("--results", required=True, type=Path, help="out/local, from demo_local.sh")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    config = load_config(args.base)
    read = lambda version, name: json.loads((args.results / version / name).read_text())

    def version(name: str, old: Path, new: Path, title: str) -> dict:
        audit = read(name, "audit.json")
        callers = read(name, "callers.json")
        samples = caller_samples(args.base, new, config)
        for caller in callers["callers"]:
            caller["samples"] = samples.get(caller["caller"], [])
        return {
            "title": title,
            "commit": str(audit["commit"])[:7],
            "tests": count_tests(new),
            "diff": [d for d in (file_diff(old, new, p) for p in DIFF_FILES) if d],
            "callers": callers,
            "money": replay(args.base, new, config),
            # Check 2's own diagnosis (countersign/diagnose.py), taken from the real check results.
            "diagnosis": read(name, "money.json").get("diagnosis"),
            "audit": audit,
        }

    first = {
        "change": {"number": 482, "title": "Refund API: take amount in rupees",
                   "branch": "bad-change", "base": "main", "route": "change"},
        "bad": version("bad-change", args.base, args.bad,
                       "Refund API: take amount in rupees (simpler for app developers)"),
        "fix": version("fix", args.bad, args.fix,
                       "Fix: refund API takes an explicit unit, paise by default"),
    }
    # The second change is meant to alter refunds, so there is no fix: the payments lead decides.
    review_audit = read("review-limit", "audit.json")
    second = {
        "change": {"number": 483, "title": "Refund API: manual review above ₹1,00,000",
                   "branch": "review-limit", "base": "main", "route": "review",
                   "reason": review_audit["sign_off"].get("reason")},
        "bad": version("review-limit", args.base, args.review,
                       "Refund API: refunds above ₹1,00,000 need manual review"),
        "fix": None,
    }
    data = {
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "api": config["api_name"],
        "approver_role": config["approver"]["role"],
        # What the request fields are called, so the website can show a request as the app sent it.
        "fields": {key: config["money"][key] for key in ("request_id", "request_amount", "request_unit",
                                                         "minor_unit", "major_unit", "noun")},
        "changes": [first, second],
        # The first change again at the top level, where older tools (the video recorder) look for it.
        **first,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        "// Generated by countersign/site.py from a real demo run. Sample data only.\n"
        "window.COUNTERSIGN = " + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";\n")
    print(f"Website data written to {args.out} "
          f"({len(data['bad']['money']['wrong'])} wrong refunds of {data['bad']['money']['replayed']}; "
          f"second change: {len(second['bad']['money']['wrong'])})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
