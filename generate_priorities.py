#!/usr/bin/env python3
"""
Refresh data/tasks.json from real Gmail + Google Chat activity
==============================================================
OPTIONAL companion to the Atlas dashboard. It reuses the data pipeline from
weekly_summary.py to pull the last 7 days of email + chat, asks Claude to
distill a prioritized to-do list, and writes it to data/tasks.json in the
schema the dashboard expects.

The dashboard does NOT require this script — it ships with seed tasks. If
credentials are missing this script prints a helpful note and exits 0.

Run:
    python generate_priorities.py
"""

import json
import os
import sys
from datetime import datetime
from pathlib import Path

# Optional .env support.
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

DATA_DIR = Path(__file__).resolve().parent / "data"
TASKS_FILE = DATA_DIR / "tasks.json"

TASK_SCHEMA_HINT = """Return a STRICT JSON array (no prose, no code fences) of 6-10 task
objects. Each object MUST have exactly these fields:
  "id": short unique string like "t1", "t2"
  "title": short imperative task title
  "detail": one-sentence context
  "priority": one of "high", "medium", "low"
  "source": "email" or "chat"
  "completed": false
  "delegated": false
  "assignees": []
  "due_date": null
  "created_at": "%s"
Base every task ONLY on the data provided. Do not invent tasks.""" % datetime.now().strftime("%Y-%m-%d")


def main() -> int:
    user_email = os.getenv("USER_EMAIL", "").strip()
    anthropic_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    sa_file = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "service-account.json")

    missing = []
    if not user_email:
        missing.append("USER_EMAIL")
    if not anthropic_key:
        missing.append("ANTHROPIC_API_KEY")
    if not os.path.exists(sa_file):
        missing.append(f"service account file ({sa_file})")

    if missing:
        print("generate_priorities: skipping live refresh — missing " + ", ".join(missing) + ".")
        print("The dashboard will keep using its seed tasks. Configure credentials to enable this.")
        return 0

    # Imports deferred so the script's --help / credential check works even
    # without google/anthropic installed.
    import anthropic

    from weekly_summary import (
        CLAUDE_MODEL,
        fetch_chat_spaces,
        fetch_email_threads,
        format_chat_data,
        format_email_data,
    )

    print(f"Fetching email + chat activity for {user_email} …")
    email_text = format_email_data(fetch_email_threads(user_email))
    chat_text = format_chat_data(fetch_chat_spaces(user_email))

    prompt = (
        "You are Atlas, an executive assistant. From the raw Gmail and Google Chat "
        "data below, extract the most important open tasks and to-dos for the "
        "executive, prioritized.\n\n"
        f"{TASK_SCHEMA_HINT}\n\n"
        f"--- EMAIL DATA ---\n{email_text}\n\n"
        f"--- GOOGLE CHAT DATA ---\n{chat_text}\n"
    )

    print("Asking Claude to prioritize …")
    client = anthropic.Anthropic(api_key=anthropic_key)
    response = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=2000,
        messages=[{"role": "user", "content": prompt}],
    )
    raw = response.content[0].text.strip()

    # Tolerate accidental code fences around the JSON.
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw[raw.find("["):]

    try:
        tasks = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"Could not parse Claude's response as JSON: {exc}")
        print("Leaving data/tasks.json unchanged.")
        return 1

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(TASKS_FILE, "w", encoding="utf-8") as fh:
        json.dump(tasks, fh, indent=2, ensure_ascii=False)

    print(f"Wrote {len(tasks)} prioritized tasks → {TASKS_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
