#!/usr/bin/env bash
set -euo pipefail

# Automated Test -> Git Commit -> GitHub Push -> Cloud Run Trigger Verification
MSG="${1:-chore: update Basmati price intelligence app}"

cd "$(dirname "$0")/.."

echo "[1/3] Running unit & integration test suite..."
python3 -m unittest discover -s tests -v

echo "[2/3] Committing and pushing to GitHub (origin/main)..."
git add -A
if git diff --cached --quiet; then
  echo "No staged changes to commit; pushing existing HEAD to origin/main..."
else
  # Bypass post-commit hook recursion when invoked via autodeploy.sh
  AUTODEPLOY_ACTIVE=1 git commit -m "$MSG"
fi
git push -u origin main

echo "[3/3] GitHub push complete -> Cloud Build trigger (paddysage / asia-south1 / ricepaddypricepredictor) automatically dispatched."
