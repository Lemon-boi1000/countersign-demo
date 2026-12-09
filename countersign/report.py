"""Check 3 (who signs off?) and the result: the PR comment and the audit record.

Reads the results of Checks 1 and 2 and decides:
  all clear  nothing risky                                   -> exit 0
  approved   risky, but the payments lead approved this commit -> exit 0
  stopped    risky and not approved                          -> exit 1 (the GitHub check fails)

Writes out/comment.md (the PR comment) and out/audit.json (the audit record).

Usage: python -m countersign.report --callers out/callers.json --money out/money.json --out-dir out
         [--approval out/approval.json] [--pr 1] [--commit abc123] [--repo team/countersign-demo]
"""

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from countersign.audit import evidence
from countersign.rule_files import RuleFilesError
from countersign.common import inr, inr_short, load_config, paint, short_count, write_json

MARKER = "<!-- countersign -->"
ARTIFACT_LINK = "{{AUDIT_LINK}}"  # filled in after the audit record is uploaded


def decide(callers: dict, money: dict, approval: dict | None) -> str:
    risky = not callers["passed"] or not money["passed"]
    if not risky:
        return "all clear"
    if approval:
        return "approved"
    return "stopped"


def comment(verdict: str, callers: dict, money: dict, approval: dict | None,
            role: str, approver: str, audit_id: str) -> str:
    api = callers["api"]
    noun = money.get("noun", "refund")
    nouns = noun + "s"
    label = money.get("data_label")
    broken = [c for c in callers["callers"] if c["affected"]]
    who = f"{role} (@{approver})"
    title = {"stopped": "Countersign stopped this change",
             "approved": f"Countersign: approved by the {role}",
             "all clear": "Countersign: all clear"}[verdict]
    summary = {
        "stopped": f"The change to **{api}** can't be merged until the {who} approves this commit, or a fix is pushed.",
        "approved": f"The change to **{api}** was risky. The {role} read the results below and approved this commit.",
        "all clear": f"The change to **{api}** is safe to merge. No sign-off is needed.",
    }[verdict]
    lines = [MARKER, f"### {title}", "", summary, ""]

    # One row per check, in plain words.
    if broken:
        names = ", ".join(c["name"].lower() for c in broken)
        row_callers = f"**{len(broken)} of {callers['total']} apps affected:** {names}"
    else:
        row_callers = f"No apps break ({callers['total']} callers checked)"
    if money["passed"]:
        row_money = f"All {money['replayed']:,} of last week's {nouns} come out right"
    else:
        row_money = f"**{money['wrong']:,} of {money['replayed']:,}** of last week's {nouns} come out wrong"
    if money.get("error"):
        row_money = f"**Couldn't check:** {money['error']}"
    if verdict == "stopped":
        row_sign = f"Waiting for the {who}"
    elif verdict == "approved":
        row_sign = f"Approved by @{approval['login']} at {approval['submitted_at']}"
    else:
        row_sign = "Not needed"
    lines += ["| Check | Result |", "|:--|:--|",
              f"| Who will break? | {row_callers} |",
              f"| Is the money right? | {row_money} |",
              f"| Who signs off? | {row_sign} |", ""]

    if money.get("error"):
        lines += ["**Why it's stopped:** Countersign couldn't trust the replay, so it stops the change "
                  "instead of guessing. Fix the cause, or ask the payments lead to approve.", ""]
    elif not money["passed"]:
        first = money["examples"][0]
        if first["after_paise"] is None:
            example = f"paid {inr(first['paid_paise'])}, now turned away (the old code sent {inr(first['before_paise'])})"
        elif first["after_paise"] > first["paid_paise"]:
            example = f"paid {inr(first['paid_paise'])}, {noun} sent {inr(first['after_paise'])}"
        elif first["before_paise"] is None:
            example = f"the old code turned it away, this change sends {inr(first['after_paise'])}"
        else:
            example = f"the old code sent {inr(first['before_paise'])}, this change sends {inr(first['after_paise'])}"
        lines += [f"**Rule broken:** {first['rule']}", f"**Example:** {example}"]
        if money.get("not_sent_paise", 0) > 0:
            lines.append(f"**In total:** {inr_short(money['not_sent_paise'])} that went out last week would be turned away")
        if money.get("over_refund_paise", 0) > 0:
            lines.append(f"**In total:** {inr_short(money['over_refund_paise'])} too much would go out")
        if money.get("under_refund_paise", 0) > 0:
            lines.append(f"**In total:** {inr_short(money['under_refund_paise'])} too little would go out")
        if money.get("charged_paise", 0) > 0:
            lines.append(f"**In total:** customers would be **charged {inr_short(money['charged_paise'])}** "
                         f"instead of refunded")
        causes = (money.get("diagnosis") or {}).get("causes") or []
        if causes:
            top = causes[0]
            lines.append(f"**Likely cause:** {top['name']} ({top['explains']:,} of {money['wrong']:,} wrong). "
                         f"{top['cause']}")
            lines.append(f"**Suggested fix:** {top['fix']}")
        lines.append("")

    if verdict == "approved":
        if approval.get("reason"):
            lines.append(f"**Reason given:** “{approval['reason']}”")
        else:
            lines.append("No reason was given with the approval.")
        lines.append("")

    # Details for anyone who wants to look closer.
    lines += ["<details><summary>Details</summary>", ""]
    if money["examples"]:
        lines += [f"**Wrong {nouns}** ({label + ', ' if label else ''}ids masked)", "",
                  "| Order | Caller | Paid | Old code sent | This change sends |", "|---|---|---:|---:|---:|"]
        for e in money["examples"]:
            after = inr(e["after_paise"]) if e["after_paise"] is not None else "turned away"
            before = inr(e["before_paise"]) if e["before_paise"] is not None else "turned away"
            lines.append(f"| `{e['order']}` | {e['caller']} | {inr(e['paid_paise'])} | {before} | **{after}** |")
        lines.append("")
    if money.get("by_caller"):
        lines += [f"**Money affected, by app** (one week{' of ' + label if label else ''})", "",
                  f"| App | Wrong {nouns} | Too much sent | Too little sent | Charged to customers | Turned away |",
                  "|---|---:|---:|---:|---:|---:|"]
        for name, app in money["by_caller"].items():
            lines.append(f"| {name} | {app['wrong']:,} | {inr_short(app['over_refund_paise'])} "
                         f"| {inr_short(app.get('under_refund_paise', 0))} "
                         f"| {inr_short(app.get('charged_paise', 0))} "
                         f"| {inr_short(app.get('not_sent_paise', 0))} |")
        lines.append("")
    lines += [f"**Who calls {api}** ({callers['total']} callers, from gateway logs)", "",
              "| Caller | Calls/day | Breaks? | Why | How we know what it sends |", "|---|---:|---|---|---|"]
    for c in callers["callers"]:
        mark = "**yes**" if c["affected"] else "no"
        lines.append(f"| {c['name']} | {short_count(c['calls_per_day'])} | {mark} | {c['reason']} "
                     f"| {c.get('evidence', '')} |")
    lines.append("")
    if callers["changed_fields"]:
        lines.append("**What changed in the API**")
        lines.append("")
        for f in callers["changed_fields"]:
            parts = [f"{k}: `{v['before']}` to `{v['after']}`" for k, v in f["changes"].items()]
            lines.append(f"- `{f['field']}` in `{f['method']} {f['path']}`: " + "; ".join(parts))
        lines.append("")
    fc = callers["format_check"]
    if fc.get("tool"):
        found = fc.get("breaking")
        result = ("couldn't run" if found is None else "no breaking changes found" if found == 0
                  else f"{found} breaking change(s)")
        lines += [f"Format check ({fc['tool']}): {result}", ""]
    elif fc.get("note"):
        lines += ["Format check: skipped, because oasdiff wasn't installed", ""]
    skipped = [r for r in money.get("rules", []) if r.get("not_checked_no_column")]
    if skipped:
        lines += ["**Rules not checked on every payment** (the replay data lacks a column they need)", ""]
        for r in skipped:
            lines.append(f"- `{r['id']}`{' (' + r['pack'] + ' pack)' if r.get('pack') else ''}: "
                         f"{r['not_checked_no_column']:,} of {money['replayed']:,} not checked")
        lines.append("")
    lines += ["</details>", "", f"Audit record `{audit_id}` · {ARTIFACT_LINK}"]
    if label:
        lines += ["", f"<sub>Countersign demo · one sample API and made-up {label}</sub>"]
    return "\n".join(lines) + "\n"


def base_commit() -> str | None:
    """The commit checked out here (the base branch, in CI), or None outside git."""
    done = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--callers", required=True, type=Path)
    parser.add_argument("--money", required=True, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--approval", type=Path, help="JSON from countersign.github approval")
    parser.add_argument("--pr", default="local")
    parser.add_argument("--commit", default="local")
    parser.add_argument("--repo", default="local")
    parser.add_argument("--tests", default="not run",
                        help="result of the normal tests: passed, failed or not run (GitHub's success/failure work too)")
    args = parser.parse_args()

    config = load_config()
    callers = json.loads(args.callers.read_text())
    money = json.loads(args.money.read_text())
    approval = None
    if args.approval and args.approval.exists():
        approval = json.loads(args.approval.read_text()) or None

    # If the rules can't be loaded now, what this decision used can't be shown: stop it.
    try:
        used = evidence(Path("."), config)
    except RuleFilesError as e:
        used = {}
        money = {**money, "passed": False, "error": money.get("error") or str(e)}

    verdict = decide(callers, money, approval)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    audit_id = f"cs-{args.pr}-{args.commit[:7]}-{now:%Y%m%dT%H%M%SZ}"
    role, approver = config["approver"]["role"], config["approver"]["github_user"]

    audit = {
        # 2: has diagnosis, field_changes, a real test result and the base commit that decided.
        "record_version": 2,
        "audit_id": audit_id,
        "created_at": now.isoformat(),
        "repo": args.repo,
        "pull_request": args.pr,
        "commit": args.commit,
        "api": callers["api"],
        "checks_run": {
            "normal_tests": {"success": "passed", "failure": "failed"}.get(args.tests, args.tests),
            "who_will_break": {"passed": callers["passed"], "callers_checked": callers["total"],
                               "callers_affected": [c["name"] for c in callers["callers"] if c["affected"]]},
            "is_the_money_right": {"passed": money["passed"], "replayed": money["replayed"],
                                   "wrong": money["wrong"],
                                   "over_refund_paise": money.get("over_refund_paise", 0),
                                   "under_refund_paise": money.get("under_refund_paise", 0),
                                   "charged_paise": money.get("charged_paise", 0),
                                   "not_sent_paise": money.get("not_sent_paise", 0),
                                   "over_refund_by_caller": money.get("by_caller", {}),
                                   "rules": money["rules"],
                                   "examples": money["examples"],
                                   "diagnosis": money.get("diagnosis"),
                                   "error": money.get("error"),
                                   "crashed": money.get("crashed", 0)},
        },
        "sign_off": {
            "needed": verdict != "all clear",
            "approver_role": role,
            "approver_github_user": approver,
            "approved_by": approval["login"] if approval else None,
            "approved_at": approval["submitted_at"] if approval else None,
            "reason": (approval.get("reason") or None) if approval else None,
        },
        "verdict": verdict,
        # Fingerprints of the rules, packs, library and data this decision used (see countersign.audit).
        "evidence": used,
        # The base-branch commit whose config and rules made this decision, so a record made from an
        # older base can be told apart (e.g. one from a re-run of an old run). With the action,
        # Countersign's own code comes from the action's version, not from this commit.
        "base_commit": base_commit(),
    }
    if money.get("data_label"):
        audit["note"] = f"Countersign demo on one sample API with made-up {money['data_label']}."
    write_json(args.out_dir / "audit.json", audit)
    text = comment(verdict, callers, money, approval, role, approver, audit_id)
    (args.out_dir / "comment.md").write_text(text)
    (args.out_dir / "verdict.txt").write_text(verdict + "\n")

    print(paint("Check 3 · Who signs off?", "bold"))
    if verdict == "stopped":
        print(paint(f"  → Needs approval from: {role}", "yellow"))
        print(paint("  ✗ STOPPED — this change can't go live yet", "red", "bold"))
    elif verdict == "approved":
        print(paint(f"  ✓ Approved by {role} (@{approval['login']})", "green", "bold"))
        if approval.get("reason"):
            print(paint(f"    Reason given: “{approval['reason']}”", "green"))
    else:
        print(paint("  ✓ No sign-off needed — ALL CLEAR", "green", "bold"))
    print(paint(f"  Audit record saved: {audit_id}", "dim"))
    return 1 if verdict == "stopped" else 0


if __name__ == "__main__":
    sys.exit(main())
