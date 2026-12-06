"""Check 2: is the money right?

Replays last week's refunds (masked sample data) through the old code and the new code,
building each request the way that caller really sends it, then checks the money rules.
The old and new code each run in a separate process (countersign/sandbox.py); this process
only reads back the amounts, so the code being judged can't change the judging.
A caller whose code is in this repo is run from the PR; every other caller is rebuilt from
its recorded requests in the gateway log.
Exits with 1 if any rule is broken, so the GitHub check fails.

Usage: python -m countersign.check_money --base <old code dir> --head <new code dir> --out out/money.json
"""

import argparse
import operator
import sys
from pathlib import Path

from countersign import rule_files
from countersign.diagnose import diagnose, headline
from countersign.sandbox import UntrustedOutput, fingerprint_files, replay, trusted_files
from countersign.common import (
    inr, inr_short, load_config, load_yaml, mask_order, paint, read_gateway_log, read_refunds, rule_values,
    write_json,
)

COMPARE = {"<=": operator.le, "<": operator.lt, ">=": operator.ge, ">": operator.gt,
           "==": operator.eq, "!=": operator.ne}
EXAMPLES_TO_SHOW = 3


def send(handler, request: dict, result_amount: str = "refund_paise") -> int | None:
    """Run the handler; return the money it sends (minor unit), or None if it rejected the request."""
    try:
        return handler(request)[result_amount]
    except (ValueError, KeyError, TypeError):
        return None


def fail_closed(out: Path, config: dict, replayed: int, problem: str) -> int:
    """The replay can't be trusted: stop the change instead of guessing."""
    write_json(out, {
        "check": "is-the-money-right", "noun": config["money"]["noun"], "data_label": config.get("data_label"),
        "replayed": replayed, "wrong": 0, "rejected": 0, "crashed": 0, "over_refund_paise": 0,
        "under_refund_paise": 0, "charged_paise": 0, "not_sent_paise": 0, "by_caller": {}, "rules": [], "examples": [], "diagnosis": None,
        "error": problem, "passed": False,
    })
    print(paint("Check 2 · Is the money right?", "bold"))
    print(paint(f"  ✗ Countersign can't trust this replay: {problem}", "red", "bold"))
    print(paint("  The change is stopped until this is fixed or the payments lead approves it.", "red"))
    return 1


def rule_holds(check: str, values: dict) -> bool:
    left, compare, right = check.split()
    value = lambda token: values[token] if token in values else float(token)
    a, b = value(left), value(right)
    if (a is None or b is None) and compare not in ("==", "!="):
        return False  # nothing to compare with (the old code refused it), so a person should look
    return COMPARE[compare](a, b)


RULE_NAMES = set(rule_values({"reference": 0, "asked": 0}, 0, 0))  # what a rule may refer to


def load_pack_rules(base: Path, config: dict, head: Path | None = None) -> list[dict]:
    """Active rules from the packs named in countersign.yaml (see countersign/rule_files.py).

    Starter packs ship with Countersign. Which packs and folders are on is read from countersign.yaml
    on the base branch, so a PR can't switch them off.
    """
    return rule_files.load_pack_rules(base, config, RULE_NAMES, head)


def public_rule(rule: dict, broken: int, no_column: int) -> dict:
    """A rule as the results show it. A private rule's check stays out: results can be public."""
    shown = {"id": rule["id"], "check": rule["check"], "message": rule["message"], "broken": broken,
             "pack": rule.get("pack"), "not_checked_no_column": no_column}
    if rule.get("private"):
        del shown["check"]
        shown["private"] = True
    return shown


def rule_applies(rule: dict, row: dict) -> bool | None:
    """True if the rule covers this payment, False if not, None if the replay data lacks the column."""
    cond = rule.get("applies_to")
    if not cond:
        return True
    if cond["field"] not in row:
        return None
    return row[cond["field"]] == cond["is"]


def app_money(app: dict) -> str:
    """One app's line in the summary: "₹19.4 lakh too much, ₹2.4 lakh too little", or what else happened."""
    parts = [f"{inr_short(app[k])} {what}" for k, what in
             (("over_refund_paise", "too much"), ("under_refund_paise", "too little"),
              ("charged_paise", "charged to customers")) if app.get(k, 0) > 0]
    if app["not_sent_paise"] > 0:
        parts.append(f"{inr_short(app['not_sent_paise'])} turned away")
    return ", ".join(parts) or "no change in amount"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", required=True, type=Path, help="folder with the old code (base branch)")
    parser.add_argument("--head", required=True, type=Path, help="folder with the new code (PR branch)")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    config = load_config(args.base)
    money = config["money"]
    noun, nouns = money["noun"], money["noun"] + "s"
    # Loaded here, before any code under test runs. This first load also refuses folders inside the PR.
    try:
        load_pack_rules(args.base, config, args.head)
        patterns = rule_files.load_patterns(args.base, config, args.head)
    except rule_files.RuleFilesError as e:
        rows = read_refunds(args.base / config["replay_data"], money)
        return fail_closed(args.out, config, len(rows), str(e))
    # Rules, replay data and the gateway log come from the base branch, so a PR can't weaken
    # the checks on itself. Only the code under test (the API and in-repo callers) comes from the PR.
    # Pack rules go first: each payment is reported under the first rule it breaks, and a broad
    # rule like "refund unchanged" would otherwise hide a specific one like "no negative refunds".
    rules = load_pack_rules(args.base, config) + load_yaml(args.base / config["rules"])["rules"]
    refunds = read_refunds(args.base / config["replay_data"], money)
    log = {e["caller"]: e for e in read_gateway_log(args.base / config["gateway_log"])}
    if len({r["id"] for r in rules}) != len(rules):
        return fail_closed(args.out, config, len(refunds), "two rules have the same id")

    # Run the old and the new code, each in its own process (see countersign/sandbox.py). This
    # process never loads the code it is judging, so that code can't rewrite the rules or the
    # results. Fingerprint our own files first, to spot anything changing them meanwhile.
    trusted = fingerprint_files(trusted_files(args.base, config))
    ids = [row["id"] for row in refunds]
    try:
        old_results = replay(args.base, args.base, config, ids)
        new_results = replay(args.base, args.head, config, ids)
        if fingerprint_files(trusted_files(args.base, config)) != trusted:
            raise UntrustedOutput("Countersign's own files changed while the code under test ran")
    except UntrustedOutput as e:
        return fail_closed(args.out, config, len(refunds), str(e))

    broken_count = {rule["id"]: 0 for rule in rules}
    no_column = {rule["id"]: 0 for rule in rules}  # payments a rule couldn't judge (missing column)
    rejected = 0
    wrong = []
    crashed = 0
    for row, old, new in zip(refunds, old_results, new_results):
        for rule in rules:
            if rule_applies(rule, row) is None:
                no_column[rule["id"]] += 1
        before, after = old["out"], new["out"]
        if after is None:
            if before is not None:
                rejected += 1
                if new["outcome"] == "crashed":
                    crashed += 1
                    reason = f"the new code crashes on a {noun} that went out before ({new['error']})"
                else:
                    reason = f"a {noun} that went out before is now turned away"
                wrong.append({"row": row, "before": before, "after": None, "rule": reason})
            continue
        values = rule_values(row, before, after)
        for rule in rules:
            if not rule_applies(rule, row):
                continue
            if not rule_holds(rule["check"], values):
                broken_count[rule["id"]] += 1
                wrong.append({"row": row, "before": before, "after": after, "rule": rule["message"]})
                break

    # Why did the money change? Match the shape of each change against the money-bug library.
    diagnosis = diagnose(wrong, patterns)

    examples = [{
        "order": mask_order(w["row"]["id"]),
        "caller": log[w["row"]["caller"]]["name"],
        "paid_paise": w["row"]["reference"],
        "before_paise": w["before"],
        "after_paise": w["after"],
        "rule": w["rule"],
    } for w in wrong[:EXAMPLES_TO_SHOW]]

    # How much money the wrong refunds move, in total and per app. Three separate totals, never
    # netted against each other (₹10 too much on one refund doesn't cancel ₹10 too little on another):
    #   too much     sent more than the old code; a refund the old code turned away counts in full
    #   too little   sent less than the old code (but something still went out)
    #   turned away  went out before, now refused
    # plus a fourth for a negative refund, which takes money from the customer instead of giving it:
    #   charged      what customers would be charged; the refund they should have had counts as too little
    over_refund = under_refund = not_sent = charged = 0
    by_caller = {}
    for w in wrong:
        before, after = w["before"], w["after"]
        old_out = before or 0
        new_out = max(after, 0) if after is not None else 0
        extra = max(new_out - old_out, 0) if after is not None else 0
        short = max(old_out - new_out, 0) if after is not None else 0
        took = max(-after, 0) if after is not None else 0
        held = before if after is None and before is not None else 0
        over_refund += extra
        under_refund += short
        charged += took
        not_sent += held
        app = by_caller.setdefault(log[w["row"]["caller"]]["name"],
                                   {"wrong": 0, "over_refund_paise": 0, "under_refund_paise": 0,
                                    "charged_paise": 0, "not_sent_paise": 0})
        app["wrong"] += 1
        app["over_refund_paise"] += extra
        app["under_refund_paise"] += short
        app["charged_paise"] += took
        app["not_sent_paise"] += held

    result = {
        "check": "is-the-money-right",
        "noun": noun,
        "data": f"{config['replay_data']}{' (' + config['data_label'] + ')' if config.get('data_label') else ''}",
        "data_label": config.get("data_label"),
        "replayed": len(refunds),
        "wrong": len(wrong),
        "rejected": rejected,
        "crashed": crashed,
        "over_refund_paise": over_refund,
        "under_refund_paise": under_refund,
        "charged_paise": charged,
        "not_sent_paise": not_sent,
        "by_caller": by_caller,
        "rules": [public_rule(r, broken_count[r["id"]], no_column[r["id"]]) for r in rules],
        "examples": examples,
        "diagnosis": diagnosis,
        "passed": not wrong,
    }
    write_json(args.out, result)

    print(paint("Check 2 · Is the money right?", "bold"))
    label = f" ({config['data_label']})" if config.get("data_label") else ""
    print(f"  Re-ran {len(refunds):,} {nouns} from last week{label} through the old and new code")
    if wrong:
        messages = sorted({w["rule"] for w in wrong})
        print(paint(f"  ✗ {len(wrong):,} of {len(refunds):,} {nouns} broke a money rule: {'; '.join(messages)}",
                    "red", "bold"))
        for e in examples:
            if e["after_paise"] is None:
                line = f"paid {inr(e['paid_paise']):>12}  →  turned away"
            elif e["after_paise"] > e["paid_paise"]:
                line = f"paid {inr(e['paid_paise']):>12}  →  {noun} sent {inr(e['after_paise'])}"
            elif e["before_paise"] is None:  # the old code turned it away; the new code sends money
                line = f"old code turned it away  →  this change sends {inr(e['after_paise'])}"
            else:  # within what was paid, but not what the old code sent
                line = f"old code sent {inr(e['before_paise']):>12}  →  this change sends {inr(e['after_paise'])}"
            print(paint(f"    {e['order']}  {e['caller']:<22} {line}", "red"))
        if over_refund > 0:
            print(paint(f"  ✗ Together they would send {inr_short(over_refund)} too much", "red", "bold"))
        if under_refund > 0:
            print(paint(f"  ✗ Together they would send {inr_short(under_refund)} too little", "red", "bold"))
        if charged > 0:
            print(paint(f"  ✗ Together they would charge customers {inr_short(charged)} instead of refunding them",
                        "red", "bold"))
        if over_refund > 0 or under_refund > 0 or charged > 0:
            for name, app in by_caller.items():
                print(paint(f"    {name:<22} {app['wrong']:>5,} {nouns}   {app_money(app)}", "red"))
        if not_sent > 0:
            print(paint(f"  ✗ Together, {inr_short(not_sent)} that went out last week would be turned away", "red", "bold"))
        if headline(diagnosis):
            print(paint(f"  → {headline(diagnosis)}", "yellow"))
            print(paint(f"    Fix: {diagnosis['causes'][0]['fix']}", "yellow"))
        return 1
    print(paint(f"  ✓ All {len(refunds):,} {nouns} follow the money rules", "green"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
