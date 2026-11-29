"""Tests for the audit ledger (countersign/audit.py) and the money history (countersign/history.py)."""

import json
import shutil

import yaml

from conftest import ROOT, change
from countersign import audit, history


def record(n, verdict="stopped"):
    return {"audit_id": f"cs-{n}", "created_at": f"2026-11-{n:02d}T10:00:00+00:00", "pull_request": n,
            "commit": f"abc{n}def", "verdict": verdict,
            "checks_run": {"is_the_money_right": {"wrong": n, "replayed": 100, "over_refund_paise": n * 100}},
            "sign_off": {"approved_by": None}}


def ledger_with(tmp_path, n=3):
    path = tmp_path / "ledger.jsonl"
    for i in range(1, n + 1):
        audit.append(path, record(i))
    return path


# The audit ledger.

def test_an_untouched_ledger_verifies(tmp_path):
    result = audit.verify(ledger_with(tmp_path))
    assert result["ok"] and result["records"] == 3 and len(result["head"]) == 64


def test_editing_an_old_record_is_caught(tmp_path):
    path = ledger_with(tmp_path)
    lines = path.read_text().splitlines()
    rec = json.loads(lines[1])
    rec["verdict"] = "all clear"            # someone quietly changes history
    lines[1] = json.dumps(rec)
    path.write_text("\n".join(lines) + "\n")
    result = audit.verify(path)
    assert not result["ok"] and "record 2" in result["problem"] and "changed" in result["problem"]


def test_deleting_a_record_is_caught(tmp_path):
    path = ledger_with(tmp_path)
    lines = path.read_text().splitlines()
    path.write_text("\n".join([lines[0], lines[2]]) + "\n")
    result = audit.verify(path)
    assert not result["ok"] and "record 2" in result["problem"]


def test_a_rebuilt_ledger_is_caught_only_with_an_outside_copy_of_the_head(tmp_path):
    """The honest limit: whoever holds the file can rebuild the whole chain. The outside copy catches it."""
    real = ledger_with(tmp_path)
    head_kept_outside = audit.verify(real)["head"]
    forged = tmp_path / "forged.jsonl"
    audit.append(forged, record(1))
    audit.append(forged, {**record(2), "verdict": "all clear"})
    audit.append(forged, record(3))
    assert audit.verify(forged)["ok"]                                  # looks fine on its own
    assert not audit.verify(forged, expected_head=head_kept_outside)["ok"]  # but not against the kept head


def test_evidence_fingerprints_every_input():
    config = yaml.safe_load((ROOT / "countersign.yaml").read_text())
    ev = audit.evidence(ROOT, config)
    assert {"config", "rules", "money_bug_library", "replay_data", "gateway_log", "pack:india"} <= set(ev)
    assert all(len(v["sha256"]) == 64 for v in ev.values())


def test_evidence_covers_packs_for_a_repo_without_a_countersign_folder(tmp_path):
    """A repo that uses the GitHub Action has no countersign/ folder of its own. The packs and the
    money-bug library it ran with must still be fingerprinted, from where Countersign loaded them."""
    repo = tmp_path / "their-repo"
    (repo / "data").mkdir(parents=True)
    for name in ("refunds_last_week.csv", "gateway_log.jsonl"):
        shutil.copy(ROOT / "data" / name, repo / "data" / name)
    shutil.copy(ROOT / "countersign" / "rules.yaml", repo / "rules.yaml")
    config = {**yaml.safe_load((ROOT / "countersign.yaml").read_text()), "rules": "rules.yaml"}
    (repo / "countersign.yaml").write_text(yaml.safe_dump(config))
    ev = audit.evidence(repo, config)
    assert {"pack:india", "money_bug_library", "rules", "replay_data"} <= set(ev)
    assert ev["pack:india"]["path"] == "countersign/packs/india.yaml"


def test_the_export_is_readable(tmp_path):
    text = audit.export(ledger_with(tmp_path))
    assert "Chain check: intact" in text and "| 2026-11-03 10:00 | 3 |" in text


# The money history.

def copy_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    for item in ("countersign.yaml", "countersign", "service", "clients", "data"):
        src = ROOT / item
        (shutil.copytree if src.is_dir() else shutil.copy)(src, repo / item)
    return repo


def test_the_current_release_sends_exactly_what_was_asked(tmp_path):
    fp = history.fingerprint(copy_repo(tmp_path), "v1")
    assert fp["overall"]["payments"] == 4180 and fp["overall"]["out_over_asked"] == 1.0
    assert fp["overall"]["exactly_as_asked"] == 1.0


def test_two_identical_releases_show_no_drift(tmp_path):
    repo = copy_repo(tmp_path)
    assert history.compare(history.fingerprint(repo, "v1"), history.fingerprint(repo, "v2"))["drift"] == []


def test_a_small_fee_creeping_in_is_flagged(tmp_path):
    """A 1% cut on every refund: no rule breaks (refund stays below what was paid), but the history sees it."""
    repo = copy_repo(tmp_path)
    v1 = history.fingerprint(repo, "v1")
    change(repo / "service/refund_api.py", '"refund_paise": amount,', '"refund_paise": amount * 99 // 100,')
    v2 = history.fingerprint(repo, "v2")
    drift = history.compare(v1, v2)["drift"]
    assert drift and all(d["change_pct"] < -0.9 for d in drift if "change_pct" in d)


def test_history_is_saved_one_release_per_line(tmp_path):
    repo = copy_repo(tmp_path)
    path = tmp_path / "history.jsonl"
    history.record(path, history.fingerprint(repo, "v1"))
    history.record(path, history.fingerprint(repo, "v2"))
    assert [h["release"] for h in history.read_history(path)] == ["v1", "v2"]
