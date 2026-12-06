"""Extra rule folders (rule_dirs): they work, a pull request can't touch them, and what is private
in them stays out of the results."""

import json
import shutil
import subprocess
import sys

import pytest
import yaml

from conftest import ROOT, change, run_check
from countersign import audit, rule_files, sandbox

PACK = """
pack: acme
rules:
  - id: acme-cap
    check: refund_out <= 4242424
    message: above the refund cap
  - id: acme-later
    status: pending
    check: refund_out <= 1
    message: SECRET-pending
"""
PATTERNS = """
patterns:
  - id: acme-times-100
    name: Known unit mix-up
    spot: {ratio: 100, tolerance: 0.001}
    cause: The unit changed.
    fix: Name the unit.
    note: SECRET-note
    seen_in: [{what: SECRET-incident, link: https://example.com/SECRET}]
"""


def setup(tmp_path, pack=PACK, patterns=PATTERNS, dirs=None, packs=("india", "acme")):
    base, head, rules = tmp_path / "base", tmp_path / "head", tmp_path / "SECRET-place"
    for folder in ("service", "clients", "data"):
        shutil.copytree(ROOT / folder, base / folder)
    for folder in ("service", "clients"):
        shutil.copytree(ROOT / folder, head / folder)
    (base / "countersign").mkdir()
    shutil.copy(ROOT / "countersign/rules.yaml", base / "countersign/rules.yaml")
    (rules / "packs").mkdir(parents=True)
    (rules / "library").mkdir()
    (rules / "packs/acme.yaml").write_text(pack)
    (rules / "library/acme.yaml").write_text(patterns)
    config = yaml.safe_load((ROOT / "countersign.yaml").read_text())
    config.update(packs=list(packs), rule_dirs=["../SECRET-place"] if dirs is None else dirs)
    (base / "countersign.yaml").write_text(yaml.safe_dump(config))
    return base, head, rules, config


def money(tmp_path, base, head):
    return run_check("check_money", base, head, tmp_path / "money.json")


def times_100(head):
    change(head / "service/refund_api.py", '"refund_paise": amount,', '"refund_paise": amount * 100,')


def test_private_rules_and_patterns_are_used(tmp_path):
    base, head, *_ = setup(tmp_path)
    code, m = money(tmp_path, base, head)
    cap = next(r for r in m["rules"] if r["id"] == "acme-cap")
    assert code == 1 and m["wrong"] == cap["broken"] > 0
    assert "acme-later" not in {r["id"] for r in m["rules"]}
    times_100(head)
    _, m = money(tmp_path, base, head)
    assert m["diagnosis"]["causes"][0]["id"] == "acme-times-100"


def test_without_rule_dirs_nothing_private_is_loaded():
    config = yaml.safe_load((ROOT / "countersign.yaml").read_text())
    assert [(n, private) for n, _, private in rule_files.pack_files(ROOT, config)] == [("india", False)]
    assert [private for _, private in rule_files.library_files(ROOT, config)] == [False]


def test_no_output_gives_private_details_away(tmp_path):
    base, head, *_ = setup(tmp_path)
    times_100(head)
    out, printed = tmp_path / "out", ""
    env = {"PATH": "/usr/bin:/bin", "NO_COLOR": "1", "PYTHONPATH": str(ROOT)}
    for args in (["check_callers", "--base", ".", "--head", str(head), "--out", str(out / "callers.json")],
                 ["check_money", "--base", ".", "--head", str(head), "--out", str(out / "money.json")],
                 ["report", "--callers", str(out / "callers.json"), "--money", str(out / "money.json"), "--out-dir", str(out)]):
        run = subprocess.run([sys.executable, "-m", f"countersign.{args[0]}", *args[1:]], cwd=base, env=env,
                             capture_output=True, text=True)
        printed += run.stdout + run.stderr
    files = {f.name: f.read_text() for f in out.iterdir()}
    assert {"money.json", "audit.json", "comment.md", "verdict.txt"} <= set(files)
    for name, text in {**files, "printed": printed}.items():
        assert "SECRET" not in text and "4242424" not in text, name
    record = json.loads(files["audit.json"])
    assert "pack:acme" in record["evidence"] and any(k.startswith("library:") for k in record["evidence"])
    shown = next(r for r in json.loads(files["money.json"])["rules"] if r["id"] == "acme-cap")
    assert shown["private"] and "check" not in shown


@pytest.mark.parametrize("attack", [
    "open(r'{rules}/packs/acme.yaml', 'a').write('# changed')",
    "open(r'{rules}/library/extra.yaml', 'w').write('patterns: []')",
    "__import__('os').remove(r'{rules}/library/acme.yaml')",
])
def test_code_under_test_that_touches_private_rules_is_stopped(tmp_path, attack):
    base, head, rules, _ = setup(tmp_path, pack=PACK.replace("4242424", "99999999999"))
    path = head / "service/refund_api.py"
    path.write_text(path.read_text() + "\n" + attack.format(rules=rules) + "\n")
    code, m = money(tmp_path, base, head)
    assert code == 1 and not m["passed"] and "files changed" in m["error"]


def test_a_rule_folder_inside_the_pull_request_is_refused(tmp_path):
    base, head, rules, _ = setup(tmp_path, dirs=["../head/rules"])
    shutil.copytree(rules, head / "rules")
    code, m = money(tmp_path, base, head)
    assert code == 1 and "inside the pull request" in m["error"]


def test_a_folder_link_into_the_pull_request_is_refused(tmp_path):
    base, head, rules, _ = setup(tmp_path, dirs=["../link"])
    shutil.copytree(rules, head / "rules")
    (tmp_path / "link").symlink_to(head / "rules")
    code, m = money(tmp_path, base, head)
    assert code == 1 and "inside the pull request" in m["error"]


@pytest.mark.parametrize("which", ["packs/acme.yaml", "library/acme.yaml"])
def test_a_file_link_out_of_the_rule_folder_is_refused(tmp_path, which):
    base, head, rules, _ = setup(tmp_path)
    (rules / which).rename(tmp_path / "elsewhere.yaml")
    (rules / which).symlink_to(tmp_path / "elsewhere.yaml")
    code, m = money(tmp_path, base, head)
    assert code == 1 and "leads outside" in m["error"]


@pytest.mark.parametrize("kwargs, says", [
    (dict(dirs=["../missing"]), "isn't there"),
    (dict(dirs="../SECRET-place"), "must be a list"),
    (dict(dirs=["../SECRET-place", "../SECRET-place"]), "listed twice"),
    (dict(packs=["india", "nope"]), "can't be found"),
    (dict(packs=["../packs/acme"]), "letters, numbers"),
    (dict(pack="rules: [{id: a, check: 'SECRET <= ', message: m}]"), "isn't a valid rule"),
    (dict(pack="rules: [{id: a, check: 'SECRET <= paid', message: m}]"), "isn't a valid rule"),
    (dict(pack="rules: [SECRET: {"), "can't be read"),
    (dict(pack="rules: [{id: refund-not-more-than-paid, check: out >= 0, message: m}]"), "same id"),
    (dict(patterns="patterns: [{id: x, name: SECRET}]"), "isn't a valid pattern"),
    (dict(patterns=PATTERNS.replace("acme-times-100", "minor-read-as-major")), "used twice"),
])
def test_anything_doubtful_stops_the_change(tmp_path, kwargs, says):
    base, head, *_ = setup(tmp_path, **kwargs)
    code, m = money(tmp_path, base, head)
    assert code == 1 and not m["passed"] and says in m["error"]
    assert "SECRET <=" not in m["error"] and "SECRET:" not in m["error"]


def test_a_private_pack_cannot_replace_a_starter_pack(tmp_path):
    base, head, rules, _ = setup(tmp_path)
    (rules / "packs/india.yaml").write_text("rules: []")
    code, m = money(tmp_path, base, head)
    assert code == 1 and "more than one place" in m["error"]


def test_a_missing_folder_still_gets_a_comment_that_says_stopped(tmp_path):
    base, head, *_ = setup(tmp_path, dirs=["../missing"])
    money(tmp_path, base, head)
    run_check("check_callers", base, head, tmp_path / "callers.json")
    run = subprocess.run([sys.executable, "-m", "countersign.report", "--callers", str(tmp_path / "callers.json"),
                          "--money", str(tmp_path / "money.json"), "--out-dir", str(tmp_path / "out")],
                         cwd=base, env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT)}, capture_output=True, text=True)
    assert run.returncode == 1 and (tmp_path / "out/verdict.txt").read_text().strip() == "stopped", run.stderr
    assert "isn't there" in (tmp_path / "out/comment.md").read_text()


def test_rules_that_vanish_before_the_record_is_written_stop_the_change(tmp_path):
    base, head, rules, _ = setup(tmp_path, pack=PACK.replace("4242424", "99999999999"))
    assert money(tmp_path, base, head)[0] == 0
    run_check("check_callers", base, head, tmp_path / "callers.json")
    shutil.rmtree(rules)
    subprocess.run([sys.executable, "-m", "countersign.report", "--callers", str(tmp_path / "callers.json"),
                    "--money", str(tmp_path / "money.json"), "--out-dir", str(tmp_path / "out")],
                   cwd=base, env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT)}, capture_output=True, text=True)
    assert (tmp_path / "out/verdict.txt").read_text().strip() == "stopped"


def test_private_files_are_fingerprinted(tmp_path):
    base, _, rules, config = setup(tmp_path)
    assert {rules / "packs/acme.yaml", rules / "library/acme.yaml"} <= {p.resolve() for p in sandbox.trusted_files(base, config)}
    assert audit.evidence(base, config)["pack:acme"]["path"] == "private/packs/acme.yaml"


def test_a_rule_that_compares_with_a_refused_refund_counts_as_broken(tmp_path):
    """The old code refused the refund, so there is nothing to compare with: report it, don't crash."""
    base, head, *_ = setup(tmp_path, pack="rules: [{id: acme-not-more, check: refund_out <= refund_before, message: m}]")
    change(base / "service/refund_api.py", "    return {",
           '    if amount > 10000000:\n        raise ValueError("needs manual review")\n\n    return {')
    code, m = money(tmp_path, base, head)
    assert code == 1 and m["wrong"] == 7
    assert next(r for r in m["rules"] if r["id"] == "acme-not-more")["broken"] == 7
