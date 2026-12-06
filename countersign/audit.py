"""The audit ledger: a tamper-evident record of every money decision Countersign made.

Every check writes one audit record (out/audit.json). This module keeps those records in a
ledger file, one JSON record per line, and links them into a chain:

  - Each record carries `evidence`: a SHA-256 fingerprint of every input the decision used
    (the rules, the compliance packs, the money-bug library, the replay data, the gateway log
    and the config). An auditor can later prove exactly which rules were in force.
  - Each record carries the fingerprint of the record before it (`prev_hash`) and its own
    fingerprint (`record_hash`). Change, delete or reorder any old record and every link after
    it stops matching, and `verify` says where.

What a chain alone can NOT stop: someone who controls the whole file can rewrite every record
and rebuild every link. So the newest `record_hash` (the "chain head") must also be kept
somewhere the team can't edit: write-once storage the customer controls (for example
S3 Object Lock), or sent to the auditor. Then a rebuilt chain no longer matches that copy.

Usage:
  python -m countersign.audit append --record out/audit.json --ledger audit/ledger.jsonl
  python -m countersign.audit verify --ledger audit/ledger.jsonl [--head <expected chain head>]
  python -m countersign.audit export --ledger audit/ledger.jsonl --out audit/report.md
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

from countersign import rule_files
from countersign.common import inr_short, paint

GENESIS = "0" * 64  # the "previous hash" of the very first record


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


HERE = Path(__file__).resolve().parent  # Countersign's own folder


def evidence(base: Path, config: dict) -> dict:
    """Fingerprints of every input a decision used.

    The config, rules, replay data and gateway log come from the base branch of the repo being
    checked. The money-bug library and the compliance packs ship with Countersign itself (the
    GitHub Action brings them), so they are fingerprinted where Countersign loaded them from.
    """
    base = Path(base)
    config_file = base / "countersign.yaml"
    files = {
        "config": config_file if config_file.exists() else base / "countersign" / "config.yaml",
        "rules": base / config["rules"],
        "money_bug_library": HERE / "library" / "money_bugs.yaml",
        "replay_data": base / config["replay_data"],
        "gateway_log": base / config["gateway_log"],
    }
    private = {}  # shown by name only, so a record doesn't reveal where private rules are kept
    for name, path, is_private in rule_files.pack_files(base, config):
        files[f"pack:{name}"] = path
        if is_private:
            private[f"pack:{name}"] = f"private/packs/{path.name}"
    for path, is_private in rule_files.library_files(base, config):
        if is_private:
            key = f"library:{len(private) + 1}:{path.name}"
            files[key], private[key] = path, f"private/library/{path.name}"

    def shown(path: Path) -> str:
        path = path.resolve()
        for root, label in ((base.resolve(), ""), (HERE, "countersign/")):
            if path.is_relative_to(root):
                return label + str(path.relative_to(root))
        return str(path)

    return {name: {"path": private.get(name) or shown(path), "sha256": sha256_file(path)}
            for name, path in files.items() if path.exists()}


def canonical(record: dict) -> bytes:
    """The exact bytes that get hashed: sorted keys, no spaces, so the hash never depends on formatting."""
    body = {k: v for k, v in record.items() if k != "record_hash"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def seal(record: dict, prev_hash: str) -> dict:
    sealed = {**record, "prev_hash": prev_hash}
    sealed["record_hash"] = hashlib.sha256(canonical(sealed)).hexdigest()
    return sealed


def read_ledger(path: Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def append(ledger: Path, record: dict) -> dict:
    """Seal a record onto the end of the chain and write it. Never rewrites earlier lines."""
    records = read_ledger(ledger)
    prev = records[-1]["record_hash"] if records else GENESIS
    sealed = seal(record, prev)
    Path(ledger).parent.mkdir(parents=True, exist_ok=True)
    with Path(ledger).open("a") as f:
        f.write(json.dumps(sealed, ensure_ascii=False) + "\n")
    return sealed


def verify(ledger: Path, expected_head: str | None = None) -> dict:
    """Recompute every link. Returns {"ok", "records", "head", "problem"}."""
    records = read_ledger(ledger)
    prev = GENESIS
    for i, rec in enumerate(records, start=1):
        if rec.get("prev_hash") != prev:
            return {"ok": False, "records": len(records), "head": None,
                    "problem": f"record {i} ({rec.get('audit_id')}) doesn't follow the record before it "
                               "(a record was removed, added or reordered)"}
        if hashlib.sha256(canonical(rec)).hexdigest() != rec.get("record_hash"):
            return {"ok": False, "records": len(records), "head": None,
                    "problem": f"record {i} ({rec.get('audit_id')}) was changed after it was written"}
        prev = rec["record_hash"]
    head = prev if records else None
    if expected_head and head != expected_head:
        return {"ok": False, "records": len(records), "head": head,
                "problem": "the chain is internally consistent but its head doesn't match the copy kept "
                           "outside the team's control, so the whole ledger may have been rebuilt"}
    return {"ok": True, "records": len(records), "head": head, "problem": None}


def export(ledger: Path) -> str:
    """A plain report an auditor can read without running any code."""
    records = read_ledger(ledger)
    check = verify(ledger)
    lines = ["# Countersign audit report", "",
             f"Records: {len(records)}  ",
             f"Chain check: {'intact' if check['ok'] else 'BROKEN: ' + check['problem']}  ",
             f"Chain head: `{check['head']}`", "",
             "Compare the chain head with the copy kept in write-once storage. If they differ, the "
             "ledger has been rewritten.", "",
             "| Date (UTC) | Pull request | Commit | Verdict | Wrong / replayed | Too much sent | Too little sent "
             "| Charged to customers | Turned away | Signed off by | Reason |",
             "|---|---|---|---|---:|---:|---:|---:|---:|---|---|"]
    for r in records:
        money = r.get("checks_run", {}).get("is_the_money_right", {})
        sign = r.get("sign_off", {})
        lines.append(
            f"| {r.get('created_at', '')[:16].replace('T', ' ')} | {r.get('pull_request')} | "
            f"`{str(r.get('commit'))[:7]}` | {r.get('verdict')} | "
            f"{money.get('wrong', 0):,} / {money.get('replayed', 0):,} | "
            f"{inr_short(money.get('over_refund_paise', 0))} | {inr_short(money.get('under_refund_paise', 0))} | "
            f"{inr_short(money.get('charged_paise', 0))} | {inr_short(money.get('not_sent_paise', 0))} | "
            f"{sign.get('approved_by') or '—'} | "
            f"{sign.get('reason') or '—'} |")
    lines += ["", "## Evidence used by the latest decision", ""]
    if records and records[-1].get("evidence"):
        lines += ["| Input | File | SHA-256 |", "|---|---|---|"]
        for name, ev in records[-1]["evidence"].items():
            lines.append(f"| {name} | `{ev['path']}` | `{ev['sha256'][:16]}…` |")
    lines += ["", "Each record also holds the full rules, results and examples; see the ledger file."]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    a = sub.add_parser("append", help="add one audit record to the ledger")
    a.add_argument("--record", required=True, type=Path)
    a.add_argument("--ledger", required=True, type=Path)
    v = sub.add_parser("verify", help="check that no record was changed, removed or reordered")
    v.add_argument("--ledger", required=True, type=Path)
    v.add_argument("--head", help="chain head kept outside the team's control, to compare with")
    e = sub.add_parser("export", help="write a report an auditor can read")
    e.add_argument("--ledger", required=True, type=Path)
    e.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    if args.command == "append":
        sealed = append(args.ledger, json.loads(args.record.read_text()))
        print(paint(f"Audit record {sealed['audit_id']} added to {args.ledger}", "green"))
        print(f"Chain head: {sealed['record_hash']}")
        print(paint("Keep a copy of the chain head in write-once storage.", "dim"))
        return 0
    if args.command == "verify":
        result = verify(args.ledger, args.head)
        if result["ok"]:
            print(paint(f"✓ Audit chain intact: {result['records']} records", "green"))
            print(f"Chain head: {result['head']}")
            return 0
        print(paint(f"✗ Audit chain broken: {result['problem']}", "red", "bold"))
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(export(args.ledger))
    print(paint(f"Audit report written to {args.out}", "green"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
