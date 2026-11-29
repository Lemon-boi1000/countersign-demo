"""Tests for the money-bug library (countersign/diagnose.py) and the India compliance pack."""

from pathlib import Path

import yaml

from conftest import ROOT, run_check
from test_refund_demo import make_rupees_change
from countersign.check_money import load_pack_rules, rule_applies
from countersign.diagnose import diagnose, load_library


def wrong(before, after, **row):
    return {"row": row, "before": before, "after": after}


def top(result):
    return result["causes"][0]["id"] if result["causes"] else None


# The money-bug library: each kind of bug is recognised from the numbers alone.

def test_paise_read_as_rupees_is_100_times_too_big():
    assert top(diagnose([wrong(90000, 9000000), wrong(4900, 490000)])) == "minor-read-as-major"


def test_rupees_read_as_paise_is_100_times_too_small():
    assert top(diagnose([wrong(90000, 900)])) == "major-read-as-minor"


def test_yen_has_no_paise():
    """Same 100x shape, but the currency column says it's yen, so the more specific pattern wins."""
    assert top(diagnose([wrong(50000, 500, currency="JPY")])) == "zero-decimal-currency"


def test_a_refund_sent_twice():
    assert top(diagnose([wrong(1000, 2000)])) == "applied-twice"


def test_gst_added_on_top_of_gst():
    assert top(diagnose([wrong(10000, 11800)])) == "gst-added-again"


def test_money_sent_the_wrong_way():
    assert top(diagnose([wrong(1000, -1000)])) == "sign-flip"


def test_a_paisa_of_rounding():
    assert top(diagnose([wrong(1000, 1001)])) == "rounding"


def test_a_fixed_fee_added_to_most_refunds():
    rows = [wrong(1000 + i, 1000 + i + 500) for i in range(9)] + [wrong(1000, 1234)]
    result = diagnose(rows)
    assert top(result) == "fixed-fee-changed" and result["causes"][0]["explains"] == 9
    assert result["unexplained"] == 1


def test_newly_refused():
    assert top(diagnose([wrong(1000, None)])) == "newly-refused"


def test_an_odd_change_stays_unexplained():
    result = diagnose([wrong(1000, 1337)])
    assert result["causes"] == [] and result["unexplained"] == 1


def test_every_pattern_has_a_cause_and_a_fix():
    for p in load_library():
        assert p["cause"].strip() and p["fix"].strip(), p["id"]


# The India compliance pack.

def test_only_active_rules_with_a_check_are_used():
    config = yaml.safe_load((ROOT / "countersign.yaml").read_text())
    ids = [r["id"] for r in load_pack_rules(ROOT, config)]
    assert ids == ["india-refund-not-negative", "india-imps-per-transaction-limit"]


def test_rail_rules_only_apply_to_their_rail():
    imps = {"applies_to": {"field": "rail", "is": "IMPS"}}
    assert rule_applies(imps, {"rail": "IMPS"}) is True
    assert rule_applies(imps, {"rail": "UPI"}) is False
    assert rule_applies(imps, {}) is None  # no rail column: not judged, and the report says so


# End to end: the demo's rupees change is now explained, not just caught.

def test_the_rupees_change_is_diagnosed(head, tmp_path):
    make_rupees_change(head)  # the demo's own bad change
    code, money = run_check("check_money", ROOT, head, tmp_path / "money.json")
    assert code == 1 and money["wrong"] == 890
    cause = money["diagnosis"]["causes"][0]
    assert cause["id"] == "minor-read-as-major" and cause["explains"] == 890
    imps = next(r for r in money["rules"] if r["id"] == "india-imps-per-transaction-limit")
    assert imps["not_checked_no_column"] == 4180  # the sample data has no rail column yet


def test_skipped_pack_rules_are_named_in_the_pr_comment(head, tmp_path):
    from countersign.report import comment
    make_rupees_change(head)
    _, money = run_check("check_money", ROOT, head, tmp_path / "money.json")
    _, callers = run_check("check_callers", ROOT, head, tmp_path / "callers.json")
    text = comment("stopped", callers, money, None, "payments lead", "lead", "cs-1")
    assert "`india-imps-per-transaction-limit` (india pack): 4,180 of 4,180 not checked" in text
