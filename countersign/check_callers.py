"""Check 1: who will break?

1. Format check: run oasdiff on the old and new API spec. It catches format changes
   (a field removed, a type narrowed), but not a change in what a number *means*.
2. Meaning check: compare each request field's unit, limit and description ourselves.
3. Work out what each caller really sends. Nobody labels that for us:
   - a caller whose code is in this repo: run its code from the PR and look at the request;
   - any other caller: take its recorded requests from the gateway log and match them with
     last week's ledger (amount equals the paise refunded -> paise; 100 times smaller -> rupees).
4. A caller breaks if it sends a changed field in a unit the new API reads differently,
   or if refunds it sent last week are above a limit the change adds.

The gateway log and the ledger come from the base branch, so a PR can't edit the evidence.

Usage: python -m countersign.check_callers --base <old code dir> --head <new code dir> --out out/callers.json
"""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

from countersign.sandbox import UntrustedOutput, fingerprint_files, replay, trusted_files
from countersign.common import (
    load_config, load_yaml, paint, read_gateway_log, read_refunds, short_count,
    unit_sent, write_json,
)

METHODS = ("get", "post", "put", "patch", "delete")


def resolve(spec: dict, schema: dict) -> dict:
    """Follow a '#/components/schemas/Name' reference."""
    ref = schema.get("$ref")
    if not ref:
        return schema
    node = spec
    for part in ref.lstrip("#/").split("/"):
        node = node[part]
    return node


def request_fields(spec: dict) -> dict:
    """{("POST", "/v1/refunds"): {"amount": {...schema...}, ...}, ...}"""
    found = {}
    for path, item in spec.get("paths", {}).items():
        for method in METHODS:
            op = item.get(method)
            if not op or "requestBody" not in op:
                continue
            body = op["requestBody"]["content"]["application/json"]["schema"]
            found[(method.upper(), path)] = resolve(spec, body).get("properties", {})
    return found


UNITS = ("paise", "rupees")  # set from countersign.yaml in main()


def unit_of(field: dict) -> str | None:
    """The unit a field is counted in: our x-unit tag, or a guess from its description."""
    if field.get("x-unit"):
        return field["x-unit"]
    text = (field.get("description") or "").lower()
    for unit in UNITS:
        if unit in text:
            return unit
    return None


def changed_fields(base: dict, head: dict) -> list[dict]:
    """Request fields whose type, unit, limit or description differ between the two specs."""
    changes = []
    head_ops = request_fields(head)
    for op, base_props in request_fields(base).items():
        head_props = head_ops.get(op, {})
        for name, old in base_props.items():
            new = head_props.get(name)
            if new is None:
                continue
            diffs = {}
            for what, before, after in (
                ("type", old.get("type"), new.get("type")),
                ("unit", unit_of(old), unit_of(new)),
                ("maximum", old.get("maximum"), new.get("maximum")),
                ("description", old.get("description"), new.get("description")),
            ):
                if before != after:
                    diffs[what] = {"before": before, "after": after}
            if diffs:
                changes.append({"method": op[0], "path": op[1], "field": name, "changes": diffs})
    return changes


def unit_api_reads(field: dict, fields_sent: set, sends: str | None) -> str | None:
    """Which unit the API will read this caller's field in.

    If the field has an 'x-unit-field' (e.g. a separate "unit" field) and the caller sends it,
    the API reads whatever unit the caller says. Otherwise it reads the field's default unit.
    """
    override = field.get("x-unit-field")
    if override and override in fields_sent:
        return sends
    return unit_of(field)


def new_limit(old: dict, new: dict) -> float | None:
    """The field's maximum, if this change adds one or lowers it."""
    limit, before = new.get("maximum"), old.get("maximum")
    if limit is not None and (before is None or limit < before):
        return limit
    return None


def format_check(base_spec: Path, head_spec: Path) -> dict:
    """Ask oasdiff (free, open source) whether the change is 'breaking' by format rules."""
    if not shutil.which("oasdiff"):
        return {"tool": None, "note": "oasdiff not installed; skipped"}
    version = subprocess.run(["oasdiff", "--version"], capture_output=True, text=True).stdout.strip()
    run = subprocess.run(
        ["oasdiff", "breaking", str(base_spec), str(head_spec), "--format", "json"],
        capture_output=True, text=True,
    )
    if run.returncode != 0:
        return {"tool": version, "note": f"oasdiff failed: {run.stderr.strip()[:200]}"}
    found = json.loads(run.stdout or "[]") or []
    return {"tool": version, "breaking": len(found), "items": [c.get("text", "") for c in found]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", required=True, type=Path, help="folder with the old code (base branch)")
    parser.add_argument("--head", required=True, type=Path, help="folder with the new code (PR branch)")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    global UNITS
    config = load_config(args.base)
    money = config["money"]
    UNITS = (money["minor_unit"], money["major_unit"])
    nouns = money["noun"] + "s"
    base_spec, head_spec = args.base / config["spec"], args.head / config["spec"]
    base, head = load_yaml(base_spec), load_yaml(head_spec)
    head_ops = request_fields(head)
    base_ops = request_fields(base)

    changes = changed_fields(base, head)
    # Evidence comes from the base branch: the PR being checked can't edit it.
    refunds = read_refunds(args.base / config["replay_data"], money)
    ledger = {row["id"]: row["asked"] for row in refunds}
    log = read_gateway_log(args.base / config["gateway_log"])
    in_repo = config.get("clients_in_repo") or {}

    # What each caller sends, built by the old and the new code in separate processes
    # (countersign/sandbox.py), so the PR's caller code can't rewrite this check.
    trusted = fingerprint_files(trusted_files(args.base, config))
    ids = [row["id"] for row in refunds]
    try:
        old_sent = {r["id"]: r["request"] for r in replay(args.base, args.base, config, ids)}
        new_sent = {r["id"]: r["request"] for r in replay(args.base, args.head, config, ids)}
        if fingerprint_files(trusted_files(args.base, config)) != trusted:
            raise UntrustedOutput("Countersign's own files changed while the code under test ran")
    except UntrustedOutput as e:
        write_json(args.out, {"check": "who-will-break", "api": config.get("api_name"), "total": len(log),
                              "passed": False, "error": str(e), "callers": []})
        print(paint("Check 1 · Who will break?", "bold"))
        print(paint(f"  ✗ Countersign can't trust this replay: {e}", "red", "bold"))
        return 1

    callers = []
    for entry in log:
        op = (entry["method"], entry["path"])
        affected, reason, evidence = False, "", ""
        sends_refunds = "recent_requests" in entry or entry["caller"] in in_repo
        if sends_refunds:
            # What this caller sent before the change, and what it will send after it.
            mine = [row for row in refunds if row["caller"] == entry["caller"]]
            old_build = lambda row: old_sent[row["id"]]
            new_build = lambda row: new_sent[row["id"]]
            # A request the new caller code failed to build comes back as None.
            failed = sum(1 for row in mine if new_build(row) is None)
            old_requests = [old_build(row) for row in mine[:5]]
            new_requests = [r for r in (new_build(row) for row in mine[:5]) if r is not None]
            seen = unit_sent(new_requests, ledger, money)
            fields_sent = {key for request in new_requests for key in request}
            if entry["caller"] in in_repo:
                evidence = f"its code in this repo ({in_repo[entry['caller']].split(':')[0]})"
            else:
                evidence = f"{seen['matched']} of {seen['of']} recorded requests are in {seen['unit']}"
        else:
            fields_sent = set(entry.get("fields_sent", []))

        uses = [c["field"] for c in changes if (c["method"], c["path"]) == op and c["field"] in fields_sent]
        if sends_refunds and failed:
            uses = []  # its requests can't be judged field by field; the failure is the finding
        if not changes:
            reason = "nothing it uses changed"
        elif not uses:
            if entry.get("fields_read"):
                reason = "reads " + ", ".join(entry["fields_read"]) + " only"
            else:
                reason = "doesn't use the changed field"
        for name in uses:
            sends = seen["unit"]
            reads = unit_api_reads(head_ops[op][name], fields_sent, sends)
            if sends != reads:
                affected = True
                reason = f"sends {name} in {sends}, new code reads {reads}"
                break
            limit = new_limit(base_ops[op][name], head_ops[op][name])
            over = sum(1 for row in mine if (new_build(row) or {}).get(name, 0) > limit) if limit is not None else 0
            if over:
                affected = True
                reason = f"{over} of its {nouns} last week were above the new limit"
                break
            reason = f"updated to {sends} in this change" if old_requests != new_requests else "works as before"
        if sends_refunds and failed:
            affected = True
            reason = f"its code in this change fails to build {failed} of its {len(mine)} requests"
        callers.append({
            "caller": entry["caller"], "name": entry["name"], "calls_per_day": entry["calls_per_day"],
            "affected": affected, "reason": reason, "evidence": evidence,
        })

    broken = [c for c in callers if c["affected"]]
    result = {
        "check": "who-will-break",
        "api": config["api_name"],
        "format_check": format_check(base_spec, head_spec),
        "changed_fields": changes,
        "callers": callers,
        "total": len(callers),
        "affected": len(broken),
        "passed": not broken,
    }
    write_json(args.out, result)

    # What the person running it sees.
    print(paint("Check 1 · Who will break?", "bold"))
    fc = result["format_check"]
    if fc.get("tool"):
        verdict = "no breaking changes found" if fc.get("breaking") == 0 else f"{fc.get('breaking', '?')} breaking change(s)"
        print(f"  Format check ({fc['tool']}): {verdict}")
    for c in changes:
        show = lambda value: "none" if value is None else value
        parts = [f"{k} {show(v['before'])} → {show(v['after'])}" for k, v in c["changes"].items() if k != "description"]
        print(f"  Changed: {c['field']} in {c['method']} {c['path']}" + (f" ({', '.join(parts)})" if parts else ""))
    if not changes:
        print("  No request fields changed meaning")
    if broken:
        print(paint(f"  ⚠ {len(broken)} of {len(callers)} callers will break:", "yellow", "bold"))
        for c in broken:
            print(paint(f"    ✗ {c['name']:<22} {short_count(c['calls_per_day']):>5} calls/day   {c['reason']}", "yellow"))
    else:
        print(paint(f"  ✓ None of the {len(callers)} callers break", "green"))
    for c in callers:
        if not c["affected"]:
            print(paint(f"    · {c['name']:<22} {short_count(c['calls_per_day']):>5} calls/day   {c['reason']}", "dim"))
    print(paint("  How we know what each app sends (no labels, worked out from evidence):", "dim"))
    for c in callers:
        if c["evidence"]:
            print(paint(f"    · {c['name']:<22} {c['evidence']}", "dim"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
