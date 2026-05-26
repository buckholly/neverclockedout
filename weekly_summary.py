#!/usr/bin/env python3
"""
Weekly Email & Chat Summary Generator
======================================
Reads your Gmail and Google Chat activity from the past 7 days and uses
Claude AI to produce a concise summary report — emailed to you and saved
locally — ready to paste into your weekly status report.

QUICK START
-----------
1. pip install -r requirements.txt
2. Copy .env.example to .env and fill in your values
3. Place your service-account.json in this directory
4. python weekly_summary.py          # run once to test
5. bash setup_cron.sh                # schedule every Friday at 11 AM

GOOGLE WORKSPACE SETUP (one-time, done by your IT/admin)
---------------------------------------------------------
A. Create a service account in Google Cloud Console:
   https://console.cloud.google.com/iam-admin/serviceaccounts
   Enable "Domain-wide Delegation" on the service account.

B. Enable these APIs in the Cloud project:
   - Gmail API
   - Google Chat API

C. In Google Workspace Admin (admin.google.com):
   Security → API Controls → Domain-wide Delegation → Add new
   Client ID: (from the service account)
   OAuth Scopes (comma-separated):
     https://www.googleapis.com/auth/gmail.readonly,
     https://www.googleapis.com/auth/gmail.send,
     https://www.googleapis.com/auth/chat.spaces.readonly,
     https://www.googleapis.com/auth/chat.messages.readonly

D. Download the service account JSON key and share it with the team
   (treat it like a password — keep it out of version control).

ENVIRONMENT VARIABLES
---------------------
  USER_EMAIL                  Your Google Workspace email address
  ANTHROPIC_API_KEY           Your Anthropic API key (https://console.anthropic.com)
  GOOGLE_SERVICE_ACCOUNT_FILE Path to the service account JSON (default: service-account.json)
  REPORT_OUTPUT_DIR           Where to save report files (default: ./reports)
"""

import base64
import os
import sys
import argparse
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import anthropic
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

# ── Configuration ──────────────────────────────────────────────────────────────

SERVICE_ACCOUNT_FILE = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "service-account.json")
USER_EMAIL           = os.getenv("USER_EMAIL", "")
ANTHROPIC_API_KEY    = os.getenv("ANTHROPIC_API_KEY", "")
REPORT_OUTPUT_DIR    = os.getenv("REPORT_OUTPUT_DIR", "./reports")

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/chat.spaces.readonly",
    "https://www.googleapis.com/auth/chat.messages.readonly",
]

MAX_EMAIL_THREADS   = 150
MAX_CHAT_MESSAGES   = 500
CLAUDE_MODEL        = "claude-opus-4-7"


# ── Google Auth ────────────────────────────────────────────────────────────────

def _credentials(user_email: str):
    """Return service-account credentials impersonating user_email."""
    creds = service_account.Credentials.from_service_account_file(
        SERVICE_ACCOUNT_FILE,
        scopes=GOOGLE_SCOPES,
    )
    return creds.with_subject(user_email)


# ── Gmail ──────────────────────────────────────────────────────────────────────

def fetch_email_threads(user_email: str) -> dict:
    """Return a summary dict of email threads from the past 7 days."""
    service = build("gmail", "v1", credentials=_credentials(user_email), cache_discovery=False)

    cutoff_ts = int((datetime.now(timezone.utc) - timedelta(days=7)).timestamp())
    query = f"after:{cutoff_ts}"

    # Collect message stubs (id + threadId)
    message_stubs = []
    page_token = None
    while len(message_stubs) < MAX_EMAIL_THREADS * 3:
        resp = service.users().messages().list(
            userId="me",
            q=query,
            maxResults=100,
            pageToken=page_token,
        ).execute()
        message_stubs.extend(resp.get("messages", []))
        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    # De-duplicate by threadId, keep first occurrence order
    seen_threads: dict[str, bool] = {}
    for stub in message_stubs:
        seen_threads.setdefault(stub["threadId"], True)
    thread_ids = list(seen_threads.keys())[:MAX_EMAIL_THREADS]

    # Fetch thread metadata (subjects, senders, message count)
    threads = []
    for tid in thread_ids:
        try:
            thread = service.users().threads().get(
                userId="me",
                id=tid,
                format="metadata",
                metadataHeaders=["Subject", "From", "To", "Date"],
            ).execute()
            threads.append(thread)
        except HttpError:
            continue

    return {
        "total_message_stubs": len(message_stubs),
        "threads": threads,
    }


def _header(msg, name: str) -> str:
    for h in msg.get("payload", {}).get("headers", []):
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


def format_email_data(data: dict) -> str:
    lines = [
        f"Total emails in last 7 days : {data['total_message_stubs']}",
        f"Unique threads              : {len(data['threads'])}",
        "",
        "THREAD LIST (subject | first sender | message count):",
    ]
    for thread in data["threads"]:
        msgs = thread.get("messages", [])
        if not msgs:
            continue
        first = msgs[0]
        subject = _header(first, "Subject") or "(no subject)"
        sender  = _header(first, "From") or "?"
        count   = len(msgs)
        lines.append(f"  [{count:>3} msg(s)]  {subject}  |  {sender}")
    return "\n".join(lines)


# ── Google Chat ────────────────────────────────────────────────────────────────

def fetch_chat_spaces(user_email: str) -> list[dict]:
    """Return messages from all Chat spaces the user belongs to, past 7 days."""
    service = build("chat", "v1", credentials=_credentials(user_email), cache_discovery=False)

    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()

    spaces_resp = service.spaces().list(pageSize=100).execute()
    spaces = spaces_resp.get("spaces", [])

    collected = []
    total_msgs = 0

    for space in spaces:
        if total_msgs >= MAX_CHAT_MESSAGES:
            break

        space_name    = space["name"]
        display_name  = space.get("displayName") or space_name
        space_type    = space.get("spaceType", "SPACE")

        try:
            msgs_resp = service.spaces().messages().list(
                parent=space_name,
                pageSize=min(200, MAX_CHAT_MESSAGES - total_msgs),
                filter=f'createTime > "{cutoff}"',
            ).execute()
        except HttpError:
            continue

        msgs = msgs_resp.get("messages", [])
        if not msgs:
            continue

        formatted = []
        for m in msgs:
            sender = m.get("sender", {}).get("displayName", "?")
            text   = (m.get("text", "") or "").replace("\n", " ")[:200]
            time   = m.get("createTime", "")[:16]  # trim to minute precision
            formatted.append({"time": time, "sender": sender, "text": text})

        collected.append({
            "name":       display_name,
            "space_type": space_type,
            "messages":   formatted,
        })
        total_msgs += len(formatted)

    return collected


def format_chat_data(spaces: list[dict]) -> str:
    total_msgs = sum(len(s["messages"]) for s in spaces)
    lines = [
        f"Active spaces in last 7 days : {len(spaces)}",
        f"Total messages               : {total_msgs}",
        "",
    ]
    for space in spaces:
        lines.append(f"SPACE: {space['name']}  [{space['space_type']}]  "
                     f"({len(space['messages'])} messages)")
        for m in space["messages"][:30]:  # cap preview per space
            lines.append(f"  {m['time']}  {m['sender']}: {m['text']}")
        if len(space["messages"]) > 30:
            lines.append(f"  ... and {len(space['messages']) - 30} more messages")
        lines.append("")
    return "\n".join(lines)


# ── Claude Summarization ───────────────────────────────────────────────────────

def summarize(email_text: str, chat_text: str, user_email: str) -> str:
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    week_start = (datetime.now() - timedelta(days=6)).strftime("%B %d")
    week_end   = datetime.now().strftime("%B %d, %Y")

    prompt = f"""You are helping {user_email} write the "What I worked on this week" section of \
their weekly status report.

Below is raw data from their Gmail inbox and Google Chat spaces for the past 7 days.
Produce a concise, factual summary using ONLY the information present in the data.
Do not invent details. If a section has nothing notable, say "Nothing significant this period."

Output ONLY the report block below — no preamble, no explanation:

============================================================
WEEKLY SUMMARY REPORT
Week of {week_start} – {week_end}
Prepared by: {user_email}
============================================================

EMAIL HIGHLIGHTS
----------------
• [Key topic / project / decision from email threads]
• [Another significant thread or action]
• [Continue as needed — aim for 3–6 bullets]

GOOGLE CHAT HIGHLIGHTS
----------------------
• [Key discussion or announcement in a space]
• [Another notable chat thread or decision]
• [Continue as needed — aim for 3–6 bullets]

KEY ACTION ITEMS & FOLLOW-UPS
------------------------------
• [Any commitments, open questions, or next steps identified]
• [...]

ACTIVITY SNAPSHOT
-----------------
[Single line: X emails across Y threads | Z Chat messages in N spaces]
============================================================

--- EMAIL DATA ---
{email_text}

--- GOOGLE CHAT DATA ---
{chat_text}
"""

    response = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=1500,
        messages=[{"role": "user", "content": prompt}],
    )
    return response.content[0].text


# ── Report Delivery ────────────────────────────────────────────────────────────

def save_report(report: str) -> Path:
    out_dir = Path(REPORT_OUTPUT_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    filename = f"weekly_summary_{datetime.now().strftime('%Y-%m-%d')}.txt"
    path = out_dir / filename
    path.write_text(report, encoding="utf-8")
    return path


def email_report(report: str, user_email: str):
    service = build("gmail", "v1", credentials=_credentials(user_email), cache_discovery=False)

    week_start = (datetime.now() - timedelta(days=6)).strftime("%b %d")
    week_end   = datetime.now().strftime("%b %d, %Y")
    subject    = f"Weekly Summary Report – {week_start}–{week_end}"

    msg = MIMEMultipart()
    msg["From"]    = user_email
    msg["To"]      = user_email
    msg["Subject"] = subject
    msg.attach(MIMEText(report, "plain", "utf-8"))

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    service.users().messages().send(userId="me", body={"raw": raw}).execute()


# ── Main ───────────────────────────────────────────────────────────────────────

def validate_env():
    errors = []
    if not USER_EMAIL:
        errors.append("USER_EMAIL is not set (export USER_EMAIL=you@company.com)")
    if not ANTHROPIC_API_KEY:
        errors.append("ANTHROPIC_API_KEY is not set")
    if not Path(SERVICE_ACCOUNT_FILE).exists():
        errors.append(f"Service account file not found: {SERVICE_ACCOUNT_FILE!r}  "
                      f"(set GOOGLE_SERVICE_ACCOUNT_FILE to override)")
    if errors:
        print("Configuration errors:")
        for e in errors:
            print(f"  ✗  {e}")
        sys.exit(1)


def log(msg: str):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def main():
    # Support loading a .env file if python-dotenv is installed
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass

    parser = argparse.ArgumentParser(
        description="Generate a weekly Gmail + Google Chat summary report."
    )
    parser.add_argument("--no-email", action="store_true",
                        help="Skip emailing the report to yourself")
    parser.add_argument("--no-save",  action="store_true",
                        help="Skip saving the report to disk")
    args = parser.parse_args()

    validate_env()
    user = USER_EMAIL

    log(f"Fetching emails for {user} …")
    email_data = fetch_email_threads(user)
    email_text = format_email_data(email_data)
    log(f"  → {email_data['total_message_stubs']} emails across "
        f"{len(email_data['threads'])} threads")

    log("Fetching Google Chat messages …")
    chat_spaces = fetch_chat_spaces(user)
    chat_text   = format_chat_data(chat_spaces)
    total_chats = sum(len(s["messages"]) for s in chat_spaces)
    log(f"  → {total_chats} messages across {len(chat_spaces)} active spaces")

    log("Generating AI summary (Claude) …")
    report = summarize(email_text, chat_text, user)

    if not args.no_save:
        path = save_report(report)
        log(f"Report saved → {path}")

    if not args.no_email:
        email_report(report, user)
        log(f"Report emailed → {user}")

    print("\n" + report)


if __name__ == "__main__":
    main()
