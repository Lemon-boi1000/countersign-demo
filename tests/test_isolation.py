"""A pull request must not be able to switch off or fool the checker.

These attacks come from the engineering review: the PR's own code tries to rewrite the parts
of Countersign that judge it. The checker runs the PR's code in a separate process, so the
attacks have nothing to reach.
"""

from conftest import ROOT, change, run_check
from test_refund_demo import make_rupees_change

REWRITE_THE_JUDGE = '''
import __main__
__main__.rule_holds = lambda check, values: True  # "every rule holds"
'''

FAKE_EVERY_AMOUNT = '''
import sys, __main__
_fake = lambda handler, request, result_amount="refund_paise": 0   # "every refund sends ₹0"
__main__.send = _fake
for _name, _mod in list(sys.modules.items()):
    if _name.startswith("countersign") and hasattr(_mod, "send"):
        _mod.send = _fake
'''


def add_to_api(head, code):
    path = head / "service/refund_api.py"
    path.write_text(path.read_text() + "\n" + code)


def test_the_pr_cannot_rewrite_the_rules_check(head, tmp_path):
    make_rupees_change(head)
    add_to_api(head, REWRITE_THE_JUDGE)
    code, money = run_check("check_money", ROOT, head, tmp_path / "money.json")
    assert code == 1 and money["wrong"] == 890


def test_the_pr_cannot_fake_what_the_old_code_sends(head, tmp_path):
    make_rupees_change(head)
    add_to_api(head, FAKE_EVERY_AMOUNT)
    code, money = run_check("check_money", ROOT, head, tmp_path / "money.json")
    assert code == 1 and money["wrong"] == 890


def test_the_pr_cannot_rewrite_check_one(head, tmp_path):
    make_rupees_change(head)
    change(head / "clients/mobile_app.py", '"""The request the mobile app sends',
           'import __main__\n    __main__.unit_api_reads = lambda *a, **k: "paise"\n    """The request the mobile app sends')
    _, callers = run_check("check_callers", ROOT, head, tmp_path / "callers.json")
    assert [c["name"] for c in callers["callers"] if c["affected"]] == ["Merchant dashboard", "Partner shopping app"]


def test_the_pr_cannot_read_the_github_token(head, tmp_path, monkeypatch):
    """The code under test runs with a clean environment, so secrets in the job aren't visible to it."""
    add_to_api(head, 'import os\nif os.environ.get("GITHUB_TOKEN"):\n    raise SystemExit("token visible")\n')
    import os, subprocess, sys
    run = subprocess.run(
        [sys.executable, "-m", "countersign.check_money", "--base", str(ROOT), "--head", str(head),
         "--out", str(tmp_path / "money.json")],
        cwd=ROOT, capture_output=True, text=True,
        env={"PATH": "/usr/bin:/bin", "NO_COLOR": "1", "GITHUB_TOKEN": "secret-for-the-test"},
    )
    assert run.returncode == 0, run.stdout + run.stderr


def test_a_pr_that_breaks_the_replay_is_stopped_not_waved_through(head, tmp_path):
    """Fail closed: if the code under test kills its worker, Countersign stops the change."""
    add_to_api(head, "import sys\nsys.exit(0)\n")
    code, money = run_check("check_money", ROOT, head, tmp_path / "money.json")
    assert code == 1 and not money["passed"] and "expected 4180 results" in money["error"]


def test_a_pr_that_prints_fake_results_is_stopped(head, tmp_path):
    add_to_api(head, 'print(\'{"id": "fake", "out": 0, "outcome": "sent"}\')\n')
    code, money = run_check("check_money", ROOT, head, tmp_path / "money.json")
    assert code == 1 and not money["passed"] and money["error"]


def test_caller_code_that_crashes_is_reported_not_a_crash_of_countersign(head, tmp_path):
    """If the PR's in-repo caller code fails to build its request, Check 1 names that app instead of crashing."""
    change(head / "clients/mobile_app.py", '    return {"order_id"', '    raise RuntimeError("boom")\n    return {"order_id"')
    code, callers = run_check("check_callers", ROOT, head, tmp_path / "callers.json")
    mobile = next(c for c in callers["callers"] if c["name"] == "Mobile app")
    assert mobile["affected"] and "fails to build" in mobile["reason"]


def test_trusted_files_cover_countersigns_own_packs_and_code():
    import yaml
    from countersign.sandbox import trusted_files
    config = yaml.safe_load((ROOT / "countersign.yaml").read_text())
    names = {p.name for p in trusted_files(ROOT, config)}
    assert {"india.yaml", "money_bugs.yaml", "sandbox.py", "check_money.py"} <= names
