"""Follow-ups to the money totals: negative refunds, the audit export and the demo site's totals."""

import json

from conftest import ROOT, change, run_check
from test_refund_demo import make_rupees_change
from countersign import audit, site
from countersign.common import inr, inr_short, load_config, read_refunds

ASKED = sum(r["asked"] for r in read_refunds(ROOT / "data/refunds_last_week.csv"))


def test_negative_refunds_say_customers_would_be_charged(head, tmp_path):
    """-₹900 instead of ₹900: the customer misses ₹900 and is charged ₹900. Both are said, not just "too little"."""
    change(head / "service/refund_api.py", '"refund_paise": amount,', '"refund_paise": -amount,')
    code, money = run_check("check_money", ROOT, head, tmp_path / "money.json")
    assert code == 1
    assert (money["over_refund_paise"], money["under_refund_paise"], money["charged_paise"]) == (0, ASKED, ASKED)
    assert sum(app["charged_paise"] for app in money["by_caller"].values()) == ASKED

    from countersign.report import comment
    callers = {"api": "refund-api", "passed": True, "total": 0, "changed_fields": [], "format_check": {},
               "callers": []}
    text = comment("stopped", callers, money, None, "payments lead", "lead", "cs-test")
    assert f"charged {inr_short(ASKED)}** instead of refunded" in text

    # The per-app table the payments lead reads before signing has a "Charged to customers" column,
    # and each app's row shows what its customers would be charged.
    assert "| Too much sent | Too little sent | Charged to customers | Turned away |" in text
    for name, app in money["by_caller"].items():
        row = next(line for line in text.splitlines() if line.startswith(f"| {name} |"))
        cells = [c.strip() for c in row.strip("|").split("|")]
        assert cells[4] == inr_short(app["charged_paise"]) and app["charged_paise"] > 0


def test_negative_amounts_are_formatted_with_the_sign_first():
    assert inr(-4900) == "-₹49.00"
    assert inr(-1) == "-₹0.01"  # divmod alone would give "₹-1.99"
    assert inr_short(-1300000000) == "-₹1.3 crore"  # not every digit
    assert inr_short(-13000000) == "-₹1.3 lakh"


def test_the_audit_export_shows_every_kind_of_money_change(tmp_path):
    """A change that only under-refunds used to show ₹0.00 in the export, which only had "Too much sent"."""
    ledger = tmp_path / "ledger.jsonl"
    audit.append(ledger, {"audit_id": "cs-1", "created_at": "2026-12-01T00:00:00+00:00", "pull_request": "1",
                          "commit": "abc1234", "verdict": "stopped", "sign_off": {},
                          "checks_run": {"is_the_money_right": {
                              "wrong": 4180, "replayed": 4180, "over_refund_paise": 0,
                              "under_refund_paise": 4458808486, "charged_paise": 0, "not_sent_paise": 100000000}}})
    report = audit.export(ledger)
    assert "| Too much sent | Too little sent | Charged to customers | Turned away |" in report
    assert f"| ₹0.00 | {inr_short(4458808486)} | ₹0.00 | {inr_short(100000000)} |" in report


def test_the_site_totals_match_check_two(head):
    """The demo site keeps its numbers (₹94.1 crore), and a smaller refund no longer subtracts from them."""
    config = load_config(ROOT)
    make_rupees_change(head)
    assert site.replay(ROOT, head, config)["over_refund_paise"] == 94116498300  # unchanged



def test_the_site_counts_smaller_refunds_separately(head):
    """Same mixed case as Check 2's test: refunds over ₹10,000 double, the rest halve. Same totals as Check 2."""
    change(head / "service/refund_api.py", '"refund_paise": amount,',
           '"refund_paise": amount * 2 if amount > 1000000 else amount // 2,')
    result = site.replay(ROOT, head, load_config(ROOT))
    assert (result["over_refund_paise"], result["under_refund_paise"]) == (3516209950, 493817975)


def test_the_site_counts_charged_refunds_like_check_two(head):
    """Every refund made negative: the site's totals match Check 2's (too little and charged, nothing too much)."""
    change(head / "service/refund_api.py", '"refund_paise": amount,', '"refund_paise": -amount,')
    result = site.replay(ROOT, head, load_config(ROOT))
    assert (result["over_refund_paise"], result["under_refund_paise"], result["charged_paise"]) == (0, ASKED, ASKED)
