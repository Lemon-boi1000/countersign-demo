"""Run a branch's code in a separate process and read back only plain numbers.

The judge (check_money, check_callers) calls replay() for the old code and the new code. Each
call starts countersign/replay_worker.py from the base branch as a separate Python process:
  - with a clean environment: no GITHUB_TOKEN or other secrets, only PATH and a temp HOME,
  - in a fresh temporary folder, with its own copy of the code under test,
  - with a time limit.
Its output is checked line by line: every payment must come back once, in order, with a
whole-number amount or none. Anything else and Countersign stops the change ("fail closed")
instead of guessing.

What this does NOT stop yet: a separate process still runs as the same user on the same
machine, so determined code could read or change other files there. The next layer is running
the worker in a locked-down container (read-only files, no network). See "Why a PR can't
switch Countersign off" in the README.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from countersign import rule_files

WORKER = Path(__file__).resolve().parent / "replay_worker.py"
OUTCOMES = {"sent", "refused", "crashed"}


class UntrustedOutput(Exception):
    """The code under test produced output Countersign can't trust."""


def _copy_code(code: Path, into: Path, config: dict) -> Path:
    """Copy the folders the worker loads code from (the handler's and in-repo callers'), nothing else."""
    targets = [config["handler"]] + list((config.get("clients_in_repo") or {}).values())
    for folder in sorted({Path(t.split(":")[0]).parent for t in targets}):
        src, dest = code / folder, into / folder
        if folder == Path("."):
            dest.mkdir(parents=True, exist_ok=True)
            for t in targets:
                shutil.copy2(code / t.split(":")[0], dest / Path(t.split(":")[0]).name)
        elif not dest.exists():
            shutil.copytree(src, dest, ignore=shutil.ignore_patterns("__pycache__", "tests"))
    return into


def replay(base: Path, code: Path, config: dict, expected_ids: list[str], timeout: int = 300) -> list[dict]:
    """Run `code` over the base branch's replay data in a separate process; return one dict per payment."""
    base, code = Path(base).resolve(), Path(code).resolve()
    with tempfile.TemporaryDirectory(prefix="countersign-") as tmp:
        tmp = Path(tmp)
        code_copy = _copy_code(code, tmp / "code", config)
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp), "PYTHONDONTWRITEBYTECODE": "1",
               "LANG": "C.UTF-8"}
        try:
            run = subprocess.run(
                [sys.executable, "-E", "-s", str(WORKER), "--base", str(base), "--code", str(code_copy)],
                cwd=tmp, env=env, capture_output=True, text=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            raise UntrustedOutput(f"the code under test took longer than {timeout} seconds")
    if run.returncode != 0:
        tail = (run.stderr or run.stdout).strip().splitlines()[-1:] or ["no output"]
        raise UntrustedOutput(f"the code under test stopped the replay ({tail[0][:200]})")

    lines = [line for line in run.stdout.splitlines() if line.strip()]
    if len(lines) != len(expected_ids):
        raise UntrustedOutput(f"expected {len(expected_ids)} results, got {len(lines)}")
    results = []
    for want, line in zip(expected_ids, lines):
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            raise UntrustedOutput("a result line isn't valid JSON")
        out = r.get("out")
        if r.get("id") != want or r.get("outcome") not in OUTCOMES \
                or (out is not None and (isinstance(out, bool) or not isinstance(out, int))) \
                or (r["outcome"] == "sent") != (out is not None):
            raise UntrustedOutput(f"result for {want} doesn't have the expected shape")
        results.append(r)
    return results


def fingerprint_files(paths: list[Path]) -> dict:
    """SHA-256 of trusted files, taken before any untrusted code runs, to spot tampering after."""
    return {str(p): hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in paths if Path(p).exists()}


def trusted_files(base: Path, config: dict) -> list[Path]:
    """The files the judging depends on: the base branch's config and data, and Countersign's own
    code, packs and money-bug library (which live with Countersign, not in the repo being checked)."""
    base, own = Path(base), Path(__file__).resolve().parent
    files = [base / "countersign.yaml", base / config["rules"], base / config["replay_data"],
             base / config["gateway_log"], base / config["spec"]]
    try:
        files += [path for _, path, _ in rule_files.pack_files(base, config)]
        files += [path for path, _ in rule_files.library_files(base, config)]
    except rule_files.RuleFilesError:
        pass  # Check 2 stops the change for this; Check 1 doesn't use these files
    files += sorted(own.glob("*.py")) + [own / "library" / "money_bugs.yaml"]
    files += [base / "countersign" / "config.yaml"]  # where older repos keep the config
    return files
