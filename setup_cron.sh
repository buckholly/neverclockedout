#!/usr/bin/env bash
# Schedules weekly_summary.py to run every Friday at 11:00 AM local time.
# Run once per machine: bash setup_cron.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="$(command -v python3)"
LOG="$SCRIPT_DIR/weekly_summary_cron.log"

CRON_LINE="0 11 * * 5 cd \"$SCRIPT_DIR\" && \"$PYTHON\" \"$SCRIPT_DIR/weekly_summary.py\" >> \"$LOG\" 2>&1"

if crontab -l 2>/dev/null | grep -qF "weekly_summary.py"; then
    echo "A weekly_summary cron job already exists."
    echo "To view or edit it:  crontab -e"
else
    (crontab -l 2>/dev/null; echo "$CRON_LINE") | crontab -
    echo "Cron job added successfully."
    echo "Schedule : every Friday at 11:00 AM"
    echo "Log file : $LOG"
    echo ""
    echo "To confirm: crontab -l | grep weekly_summary"
    echo "To remove : crontab -e  (then delete the line)"
fi
