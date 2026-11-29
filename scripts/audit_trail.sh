#!/usr/bin/env bash
# The audit trail lives on its own branch, audit-trail: ledger.jsonl (every Countersign decision,
# hash-chained) and money-history.jsonl (a money fingerprint per release of main).
# Used by .github/workflows/audit-trail.yml.
#
#   scripts/audit_trail.sh open             check out the branch into ./trail (creating it if needed)
#   scripts/audit_trail.sh save "<message>" commit what changed in ./trail and push it
#
# Needs GH_TOKEN and GITHUB_REPOSITORY (GitHub Actions sets both).
set -euo pipefail
BRANCH=audit-trail
URL="https://x-access-token:${GH_TOKEN}@github.com/${GITHUB_REPOSITORY}.git"

case "${1:-}" in
  open)
    if git ls-remote --exit-code "$URL" "refs/heads/$BRANCH" >/dev/null; then
      git clone -q --depth 1 --branch "$BRANCH" "$URL" trail
    else
      git init -q -b "$BRANCH" trail
      git -C trail remote add origin "$URL"
      printf '# Countersign audit trail\n\nWritten by `.github/workflows/audit-trail.yml`. Do not edit by hand:\nthe ledger is hash-chained, and any change shows up in `python -m countersign.audit verify`.\n' > trail/README.md
    fi
    git -C trail config user.name "github-actions[bot]"
    git -C trail config user.email "41898282+github-actions[bot]@users.noreply.github.com"
    ;;
  save)
    cd trail
    git add -A
    if git diff --cached --quiet; then echo "nothing to save"; exit 0; fi
    git commit -q -m "$2"
    git push -q origin "HEAD:refs/heads/$BRANCH"
    ;;
  *)
    sed -n '2,8p' "$0"
    exit 2
    ;;
esac
