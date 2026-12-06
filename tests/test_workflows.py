"""The workflows and the action: no GitHub token is left where a pull request's code could read it,
and a failed download of an optional tool doesn't block a change."""

import os
import subprocess

import pytest
import yaml

from conftest import ROOT
from countersign.report import comment

# Every file whose jobs run code from a pull request.
RUNS_PR_CODE = ["action.yml", ".github/workflows/countersign.yml", ".github/workflows/selftest.yml"]


def steps(name):
    data = yaml.safe_load((ROOT / name).read_text())
    if "runs" in data:
        return data["runs"]["steps"]
    return [step for job in data["jobs"].values() for step in job["steps"]]


@pytest.mark.parametrize("name", RUNS_PR_CODE)
def test_no_checkout_leaves_the_token_behind(name):
    checkouts = [s for s in steps(name) if s.get("uses", "").startswith("actions/checkout@")]
    assert checkouts
    for s in checkouts:
        assert s.get("with", {}).get("persist-credentials") is False, f"{name}: {s}"


def test_every_workflow_that_runs_on_a_pull_request_is_covered():
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        data = yaml.safe_load(path.read_text())
        on = data.get("on", data.get(True))  # YAML reads the key `on` as True
        assert "pull_request_target" not in on, path.name
        if "pull_request" in on:
            assert f".github/workflows/{path.name}" in RUNS_PR_CODE


@pytest.mark.parametrize("name", ["action.yml", ".github/workflows/countersign.yml"])
@pytest.mark.parametrize("fails", ["curl", "tar", "sudo", None])
def test_a_failed_oasdiff_download_is_reported_and_not_fatal(name, fails, tmp_path):
    script = next(s["run"] for s in steps(name) if "oasdiff.tar.gz" in s.get("run", ""))
    script = "\n".join(line for line in script.splitlines() if "${{" not in line)
    for tool in ("curl", "tar", "sudo", "pip"):
        (tmp_path / tool).write_text(f"#!/bin/sh\nexit {22 if tool == fails else 0}\n")
        (tmp_path / tool).chmod(0o755)
    run = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script], capture_output=True, text=True,
                         env={"PATH": f"{tmp_path}:/usr/bin:/bin"})
    assert run.returncode == 0, run.stderr
    assert ("format check is skipped" in run.stdout) == (fails is not None)


@pytest.mark.parametrize("found, says", [
    ({"tool": None, "note": "oasdiff not installed; skipped"}, "Format check: skipped"),
    ({"tool": "oasdiff 1", "note": "oasdiff failed: x"}, "couldn't run"),
    ({"tool": "oasdiff 1", "breaking": 0}, "no breaking changes found"),
    ({"tool": "oasdiff 1", "breaking": 2}, "2 breaking change(s)"),
])
def test_the_comment_says_what_happened_to_the_format_check(found, says):
    callers = {"api": "a", "passed": True, "total": 0, "changed_fields": [], "format_check": found, "callers": []}
    money = {"passed": True, "replayed": 1, "wrong": 0, "examples": []}
    text = comment("all clear", callers, money, None, "lead", "lead", "cs-test")
    assert says in text and "None" not in text


def test_the_credentials_check_in_ci_notices_a_token(tmp_path):
    """The step in selftest.yml really fails when a checkout leaves a credentials file or git config."""
    script = next(s["run"] for s in steps(".github/workflows/selftest.yml") if "git-credentials" in s.get("run", ""))
    temp = tmp_path / "temp"
    temp.mkdir()
    for repo in ("action", "base", "head"):
        subprocess.run(["git", "init", "-q", str(tmp_path / repo)], check=True)
    go = lambda: subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, capture_output=True, text=True,
                                env={**os.environ, "RUNNER_TEMP": str(temp)}).returncode
    assert go() == 0
    (temp / "git-credentials-1.config").write_text("x")
    assert go() == 1
    (temp / "git-credentials-1.config").unlink()
    subprocess.run(["git", "-C", str(tmp_path / "head"), "config", "includeIf.gitdir:/x.path", "/y"], check=True)
    assert go() == 1


def all_run_scripts():
    files = ["action.yml"] + sorted(f".github/workflows/{p.name}" for p in (ROOT / ".github/workflows").glob("*.yml"))
    return [(name, s.get("name", s["run"][:40]), s["run"]) for name in files for s in steps(name) if "run" in s]


def test_no_value_is_pasted_into_a_shell_command():
    """GitHub pastes ${{ }} into a script before the shell reads it, so a quote or $( ) in the value
    becomes a command. Values go in through `env:` instead, where the shell reads them as text."""
    pasted = [(name, step) for name, step, script in all_run_scripts() if "${{" in script]
    assert not pasted, pasted


def test_the_audit_trail_reads_the_record_path_as_text(tmp_path):
    """A record path with shell code in it is passed to the ledger as it is, and runs nothing."""
    script = next(run for name, step, run in all_run_scripts() if "--record" in run)
    bin_ = tmp_path / "bin"
    (bin_ / "scripts").mkdir(parents=True)
    (bin_ / "python").write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done >> "$LOG"\n')
    (bin_ / "scripts/audit_trail.sh").write_text("#!/bin/sh\nexit 0\n")
    for f in (bin_ / "python", bin_ / "scripts/audit_trail.sh"):
        f.chmod(0o755)
    hostile = 'artifact/x"; touch "$PWNED"; echo "$(touch $PWNED)/audit.json'
    log, pwned = tmp_path / "log", tmp_path / "pwned"
    subprocess.run(["bash", "-e", "-c", script], cwd=bin_, capture_output=True, text=True,
                   env={"PATH": f"{bin_}:/usr/bin:/bin", "RECORD": hostile, "LOG": str(log), "PWNED": str(pwned),
                        "RUN_ID": "1", "ATTEMPT": "1", "GITHUB_STEP_SUMMARY": str(tmp_path / "summary")})
    assert not pwned.exists()
    assert hostile in log.read_text().splitlines()
