#!/usr/bin/env bash
# Sets up two scheduled tasks:
#   1. weekly_summary.py      — every Friday at 11:00 AM (personal summary)
#   2. staff_weekly_reports.py — every Monday at 9:00 AM (staff report consolidator)
#
# Run once per machine: bash setup_cron.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="$(command -v python3)"

SUMMARY_LOG="$SCRIPT_DIR/weekly_summary_cron.log"
STAFF_LOG="$SCRIPT_DIR/staff_reports_cron.log"

# Friday 11 AM — personal weekly summary
SUMMARY_CRON="0 11 * * 5 cd \"$SCRIPT_DIR\" && \"$PYTHON\" \"$SCRIPT_DIR/weekly_summary.py\" >> \"$SUMMARY_LOG\" 2>&1"

# Monday 9 AM — staff weekly report consolidator (reads Fri/Sat reports)
STAFF_CRON="0 9 * * 1 cd \"$SCRIPT_DIR\" && \"$PYTHON\" \"$SCRIPT_DIR/staff_weekly_reports.py\" >> \"$STAFF_LOG\" 2>&1"

CURRENT_CRONTAB="$(crontab -l 2>/dev/null || true)"
ADDED=0

if echo "$CURRENT_CRONTAB" | grep -qF "weekly_summary.py"; then
    echo "[skip] weekly_summary cron already exists."
else
    CURRENT_CRONTAB="${CURRENT_CRONTAB}"$'\n'"${SUMMARY_CRON}"
    ADDED=$((ADDED + 1))
    echo "[added] weekly_summary.py — every Friday at 11:00 AM"
fi

if echo "$CURRENT_CRONTAB" | grep -qF "staff_weekly_reports.py"; then
    echo "[skip] staff_weekly_reports cron already exists."
else
    CURRENT_CRONTAB="${CURRENT_CRONTAB}"$'\n'"${STAFF_CRON}"
    ADDED=$((ADDED + 1))
    echo "[added] staff_weekly_reports.py — every Monday at 9:00 AM"
fi

if [ "$ADDED" -gt 0 ]; then
    echo "$CURRENT_CRONTAB" | crontab -
    echo ""
    echo "Summary log : $SUMMARY_LOG"
    echo "Staff log   : $STAFF_LOG"
fi

echo ""
echo "Current schedule:"
crontab -l 2>/dev/null | grep -E "weekly_summary|staff_weekly" || echo "  (none found — check crontab -l)"
echo ""
echo "To view all jobs : crontab -l"
echo "To edit          : crontab -e"
