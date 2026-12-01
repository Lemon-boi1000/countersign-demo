"""The demo's own story, end to end: each change gives the numbers the README quotes."""

from conftest import ROOT, change, run_check


def test_an_unchanged_api_is_all_clear(head, tmp_path):
    code, callers = run_check("check_callers", ROOT, head, tmp_path / "callers.json")
    assert callers["passed"] and callers["total"] == 8
    code, money = run_check("check_money", ROOT, head, tmp_path / "money.json")
    assert code == 0 and money["passed"] and money["replayed"] == 4180


def make_rupees_change(head):
    """The bad change: the API reads rupees, and only the mobile app is updated."""
    change(head / "service/refund_api.py", '"refund_paise": amount,', '"refund_paise": round(amount * 100),')
    change(head / "service/refund_api.py", "not isinstance(amount, int)", "not isinstance(amount, (int, float))")
    change(head / "service/openapi.yaml", "description: Amount to refund, in paise (₹1 = 100 paise).\n          x-unit: paise",
           "description: Amount to refund, in rupees (for example 900 or 49.50).\n          x-unit: rupees")
    change(head / "clients/mobile_app.py", '"amount": refund_paise}', '"amount": refund_paise / 100}')


def test_reading_rupees_breaks_the_two_apps_that_still_send_paise(head, tmp_path):
    make_rupees_change(head)
    _, callers = run_check("check_callers", ROOT, head, tmp_path / "callers.json")
    broken = [c["name"] for c in callers["callers"] if c["affected"]]
    assert broken == ["Merchant dashboard", "Partner shopping app"]
    mobile = callers["callers"][0]
    assert mobile["reason"] == "updated to rupees in this change" and "clients/mobile_app.py" in mobile["evidence"]

    code, money = run_check("check_money", ROOT, head, tmp_path / "money.json")
    assert code == 1
    assert (money["wrong"], money["replayed"]) == (890, 4180)
    assert money["over_refund_paise"] == 94116498300  # ₹94.1 crore
    first = money["examples"][0]
    assert (first["paid_paise"], first["after_paise"]) == (90000, 9000000)  # ₹900 -> ₹90,000


def test_a_new_limit_turns_away_seven_big_refunds(head, tmp_path):
    change(head / "service/refund_api.py", '    return {', '    if amount > 10000000:\n        raise ValueError("needs manual review")\n\n    return {')
    change(head / "service/openapi.yaml", "          x-unit: paise", "          maximum: 10000000\n          x-unit: paise")
    _, callers = run_check("check_callers", ROOT, head, tmp_path / "callers.json")
    assert [c["name"] for c in callers["callers"] if c["affected"]] == ["Mobile app"]
    code, money = run_check("check_money", ROOT, head, tmp_path / "money.json")
    assert code == 1 and (money["wrong"], money["rejected"]) == (7, 7)
    assert money["not_sent_paise"] == 100000000  # ₹10.0 lakh


def test_a_pull_request_cannot_edit_the_evidence(head, tmp_path):
    """The gateway log and replay data are read from the base branch, never from the PR."""
    make_rupees_change(head)
    (head / "data").mkdir()
    (head / "data/gateway_log.jsonl").write_text("")          # the PR empties the log
    (head / "data/refunds_last_week.csv").write_text("order_id,caller,paid_paise,refund_paise\n")
    code, money = run_check("check_money", ROOT, head, tmp_path / "money.json")
    assert code == 1 and money["wrong"] == 890


def test_a_refund_that_gets_smaller_is_caught(head, tmp_path):
    """₹900 -> ₹9 is within what was paid, but it isn't what the old code sent."""
    change(head / "service/refund_api.py", '"refund_paise": amount,', '"refund_paise": amount // 100,')
    code, money = run_check("check_money", ROOT, head, tmp_path / "money.json")
    assert code == 1 and money["wrong"] == money["replayed"] == 4180
    # Less money goes out, not more: counted as "too little", never as a negative "too much".
    assert money["over_refund_paise"] == 0 and money["under_refund_paise"] == 4458808486
    assert_per_app_totals_add_up(money)
    first = money["examples"][0]
    assert (first["before_paise"], first["after_paise"]) == (90000, 900)
    assert first["rule"] == "a refund must not change unless the payments lead signs off"


def test_a_refund_the_old_code_turned_away_is_reported(head, tmp_path):
    """If the new code sends money the old code refused, the report says so instead of crashing."""
    import shutil
    from countersign.report import comment

    base = tmp_path / "base"
    for folder in ("service", "clients", "data"):
        shutil.copytree(ROOT / folder, base / folder)
    (base / "countersign").mkdir()
    shutil.copy(ROOT / "countersign.yaml", base / "countersign.yaml")
    shutil.copy(ROOT / "countersign/rules.yaml", base / "countersign/rules.yaml")
    change(base / "service/refund_api.py", '    return {', '    if amount > 10000000:\n        raise ValueError("needs manual review")\n\n    return {')

    code, money = run_check("check_money", base, head, tmp_path / "money.json")
    assert code == 1 and money["wrong"] == 7
    assert all(e["before_paise"] is None for e in money["examples"])
    # Money the old code wouldn't have sent at all counts in full as "too much", not as ₹0.
    assert money["over_refund_paise"] == 100000000 and money["not_sent_paise"] == 0
    assert_per_app_totals_add_up(money)

    callers = {"api": "refund-api", "passed": True, "total": 0, "changed_fields": [], "format_check": {},
               "callers": []}
    text = comment("stopped", callers, money, None, "payments lead", "lead", "cs-test")
    assert "the old code turned it away" in text

    from countersign.dashboard import build
    audit = {"verdict": "stopped", "sign_off": {"approver_role": "payments lead"},
             "commit": "abc1234", "audit_id": "cs-test", "created_at": "2026-12-01T00:00:00+00:00"}
    page = build(callers, money, audit, "1", "test")
    assert "turned away" in page


def test_india_pack_rules_are_reported_before_the_general_rules(head, tmp_path):
    """A negative refund breaks the India pack and "refund unchanged"; the specific rule is the one shown."""
    change(head / "service/refund_api.py", '"refund_paise": amount,', '"refund_paise": -amount,')
    code, money = run_check("check_money", ROOT, head, tmp_path / "money.json")
    assert code == 1 and money["wrong"] == 4180
    broken = {r["id"]: r["broken"] for r in money["rules"]}
    assert broken["india-refund-not-negative"] == 4180 and broken["refund-unchanged"] == 0
    assert money["examples"][0]["rule"].startswith("a refund can't be a negative amount")


def test_too_much_and_too_little_are_not_netted(head, tmp_path):
    """Refunds over ₹10,000 double, smaller ones halve: both totals show, neither cancels the other."""
    change(head / "service/refund_api.py", '"refund_paise": amount,',
           '"refund_paise": amount * 2 if amount > 1000000 else amount // 2,')
    code, money = run_check("check_money", ROOT, head, tmp_path / "money.json")
    assert code == 1
    assert (money["over_refund_paise"], money["under_refund_paise"]) == (3516209950, 493817975)
    assert_per_app_totals_add_up(money)

    from countersign.report import comment
    callers = {"api": "refund-api", "passed": True, "total": 0, "changed_fields": [], "format_check": {},
               "callers": []}
    text = comment("stopped", callers, money, None, "payments lead", "lead", "cs-test")
    assert "too little would go out" in text and "Too little sent" in text


def test_smaller_refunds_do_not_cancel_bigger_ones(head, tmp_path):
    """Refunds under ₹10,000 double and the rest halve: the extra sent is reported in full, not netted."""
    change(head / "service/refund_api.py", '"refund_paise": amount,',
           '"refund_paise": amount * 2 if amount < 1000000 else amount // 2,')
    code, money = run_check("check_money", ROOT, head, tmp_path / "money.json")
    assert code == 1 and money["wrong"] == 4180
    assert money["over_refund_paise"] == 987635950
    from countersign.common import inr_short, read_refunds
    rows = read_refunds(ROOT / "data/refunds_last_week.csv")
    increases = sum(r["asked"] for r in rows if r["asked"] < 1000000)  # each doubles, so the extra is the amount
    assert money["over_refund_paise"] == increases
    assert inr_short(money["over_refund_paise"]) == "₹98.8 lakh"  # netted, it would read ₹76.1 lakh
    assert all(app["over_refund_paise"] >= 0 for app in money["by_caller"].values())


def assert_per_app_totals_add_up(money):
    """Every overall total is the sum of the per-app ones, and none is negative."""
    for key in ("wrong", "over_refund_paise", "under_refund_paise", "not_sent_paise"):
        per_app = [app[key] for app in money["by_caller"].values()]
        assert sum(per_app) == money[key], key
        assert all(v >= 0 for v in per_app), key


def test_too_little_reaches_the_terminal_dashboard_and_audit_record(head, tmp_path):
    """Every refund divided by 100: "too little" shows everywhere a reader looks, with the exact amount."""
    import json
    import subprocess
    import sys
    from countersign.common import inr_short
    from countersign.dashboard import build

    change(head / "service/refund_api.py", '"refund_paise": amount,', '"refund_paise": amount // 100,')
    out = tmp_path / "out"
    run = subprocess.run([sys.executable, "-m", "countersign.check_money", "--base", str(ROOT), "--head", str(head),
                          "--out", str(out / "money.json")],
                         cwd=ROOT, capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "NO_COLOR": "1"})
    too_little = inr_short(4458808486)
    assert f"Together they would send {too_little} too little" in run.stdout

    callers = {"check": "who-will-break", "api": "refund-api", "passed": True, "total": 0, "affected": 0,
               "changed_fields": [], "format_check": {}, "callers": []}
    (out / "callers.json").write_text(json.dumps(callers))
    subprocess.run([sys.executable, "-m", "countersign.report", "--callers", str(out / "callers.json"),
                    "--money", str(out / "money.json"), "--out-dir", str(out)],
                   cwd=ROOT, capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "NO_COLOR": "1"})
    audit = json.loads((out / "audit.json").read_text())
    assert audit["checks_run"]["is_the_money_right"]["under_refund_paise"] == 4458808486
    assert f"{too_little} too little would go out" in (out / "comment.md").read_text()

    money = json.loads((out / "money.json").read_text())
    assert f"{too_little} too little would go out" in build(callers, money, audit, "1", "test")


def test_each_app_line_says_what_happened_to_its_money():
    """An app whose refunds broke a rule without changing amount isn't labelled "turned away"."""
    from countersign.check_money import app_money
    app = lambda over=0, under=0, held=0: {"wrong": 1, "over_refund_paise": over, "under_refund_paise": under,
                                           "not_sent_paise": held}
    assert app_money(app()) == "no change in amount"
    assert app_money(app(held=90000)) == "₹900.00 turned away"
    assert app_money(app(over=90000, under=4900)) == "₹900.00 too much, ₹49.00 too little"
    assert app_money(app(over=90000, held=4900)) == "₹900.00 too much, ₹49.00 turned away"
