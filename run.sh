#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════════════
# MP Revenue Causelist — Multi-Court Launcher
# ═══════════════════════════════════════════════════════════════════════════
#
# Usage:
#   ./run.sh remp              # Run MP Revenue only
#   ./run.sh haryana           # Run Haryana only
#   ./run.sh remp,haryana      # Run MP then Haryana sequentially
#   ./run.sh all               # Run ALL courts found in courts/*.env
#   ./run.sh                   # Same as: ./run.sh all
#
# Why shell, not Python?
#   Isolation — if court A's scraper crashes, court B still runs.
#   Each court is a separate process with its own DB connections.

set -euo pipefail

COURTS="${1:-all}"

# ── Resolve "all" to all available court env files ───────────────────────
if [ "$COURTS" = "all" ]; then
    COURT_FILES=$(ls courts/*.env 2>/dev/null || true)
    if [ -z "$COURT_FILES" ]; then
        echo "ERROR: No courts/*.env files found."
        exit 1
    fi
    COURTS=""
    for f in $COURT_FILES; do
        name=$(basename "$f" .env)
        COURTS="${COURTS}${name},"
    done
    COURTS="${COURTS%,}"  # trim trailing comma
    echo "=== Found courts: $COURTS ==="
fi

# ── Run each court sequentially ──────────────────────────────────────────
IFS=',' read -ra COURT_LIST <<< "$COURTS"
FAILED=""

for court in "${COURT_LIST[@]}"; do
    court_env="courts/${court}.env"
    if [ ! -f "$court_env" ]; then
        echo "WARNING: $court_env not found — skipping $court"
        FAILED="${FAILED}${court}(missing.env),"
        continue
    fi

    echo ""
    echo "═══════════════════════════════════════════════════════════════"
    echo "  COURT: $court  |  $(date '+%Y-%m-%d %H:%M:%S')"
    echo "═══════════════════════════════════════════════════════════════"

    export COURT="$court"
    if python main.py; then
        echo "  $court — DONE"
    else
        echo "  $court — FAILED (exit code $?)"
        FAILED="${FAILED}${court},"
    fi
done

echo ""
echo "═══════════════════════════════════════════════════════════════"
if [ -z "$FAILED" ]; then
    echo "  ALL COURTS COMPLETED SUCCESSFULLY"
else
    echo "  FAILED: ${FAILED%,}"
fi
echo "═══════════════════════════════════════════════════════════════"