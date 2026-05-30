#!/usr/bin/env python3
"""
Staff Weekly Report Consolidator
==================================
Scans the manager's Gmail inbox for staff "weekly report" emails sent on
Friday and Saturday, then uses Claude AI to produce two consolidated reports:

  Report 1 — FULL CONSOLIDATED REPORT (manager copy)
    All staff activity combined into one readable summary, including all
    financial data from Caleigh@chpws.com.  For the manager's eyes only.

  Report 2 — STAFF DISTRIBUTION REPORT (sanitized)
    Same consolidated content, but all sensitive financial data from
    Caleigh@chpws.com has been removed and replaced with [REDACTED].
    Safe to forward to the entire team.

Both reports are emailed to the manager and saved locally.

QUICK START
-----------
1. pip install -r requirements.txt
2. Copy .env.example to .env and fill in values
3. Place service-account.json in this directory
4. python staff_weekly_reports.py            # auto-detects last Fri/Sat window
5. bash setup_cron.sh                        # schedule every Monday at 9 AM

GOOGLE WORKSPACE SETUP (one-time, done by IT/admin)
----------------------------------------------------
Same service account as weekly_summary.py.
Required OAuth scopes:
  https://www.googleapis.com/auth/gmail.readonly
  https://www.googleapis.com/auth/gmail.send

ENVIRONMENT VARIABLES
---------------------
  USER_EMAIL                  Manager's Google Workspace email
  ANTHROPIC_API_KEY           Anthropic API key
  GOOGLE_SERVICE_ACCOUNT_FILE Path to service account JSON (default: service-account.json)
  REPORT_OUTPUT_DIR           Where to save reports (default: ./reports)
  FINANCIAL_SENDER            Email address whose financial data gets redacted
                              in Report 2 (default: Caleigh@chpws.com)
  REPORT_SUBJECT_QUERY        Subject phrase to search for (default: weekly report)
"""

import base64
import os
import re
import sys
import argparse
from datetime import datetime, timedelta, timezone, date
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Optional

import anthropic
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ── Configuration ──────────────────────────────────────────────────────────────

SERVICE_ACCOUNT_FILE  = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "service-account.json")
USER_EMAIL            = os.getenv("USER_EMAIL", "")
ANTHROPIC_API_KEY     = os.getenv("ANTHROPIC_API_KEY", "")
REPORT_OUTPUT_DIR     = os.getenv("REPORT_OUTPUT_DIR", "./reports")
FINANCIAL_SENDER      = os.getenv("FINANCIAL_SENDER", "Caleigh@chpws.com")
REPORT_SUBJECT_QUERY  = os.getenv("REPORT_SUBJECT_QUERY", "weekly report")

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
]

CLAUDE_MODEL  = "claude-opus-4-7"
MAX_MESSAGES  = 100   # max weekly-report emails to process per run


# ── Google Auth ────────────────────────────────────────────────────────────────

def _credentials(user_email: str):
    """Return service-account credentials impersonating user_email."""
    creds = service_account.Credentials.from_service_account_file(
        SERVICE_ACCOUNT_FILE,
        scopes=GOOGLE_SCOPES,
    )
    return creds.with_subject(user_email)


# ── Date Window ────────────────────────────────────────────────────────────────

def get_report_window(anchor: Optional[date] = None) -> tuple[date, date]:
    """
    Return (friday, saturday) for the most recent Fri–Sat reporting weekend.

    Examples (given today's weekday):
      Monday  → previous Friday & Saturday
      Friday  → today & tomorrow
      Sunday  → yesterday & the day before
    """
    today = anchor or date.today()
    # weekday(): Mon=0 Tue=1 Wed=2 Thu=3 Fri=4 Sat=5 Sun=6
    days_since_friday = (today.weekday() - 4) % 7
    friday   = today - timedelta(days=days_since_friday)
    saturday = friday + timedelta(days=1)
    return friday, saturday


# ── Gmail ──────────────────────────────────────────────────────────────────────

def _b64decode_part(part: dict) -> str:
    """Decode a MIME part body from URL-safe base64."""
    data = part.get("body", {}).get("data", "")
    if not data:
        return ""
    missing_padding = (4 - len(data) % 4) % 4
    padded = data + "=" * missing_padding
    try:
        return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")
    except Exception:
        return ""


def _extract_text_body(payload: dict) -> str:
    """
    Recursively extract a plain-text representation from a Gmail message payload.
    Prefers text/plain; falls back to stripped text/html.
    """
    mime_type = payload.get("mimeType", "")

    if mime_type == "text/plain":
        return _b64decode_part(payload)

    if mime_type == "text/html":
        raw = _b64decode_part(payload)
        text = re.sub(r"<[^>]+>", " ", raw)
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    plain_parts: list[str] = []
    html_parts:  list[str] = []
    other_parts: list[str] = []

    for part in payload.get("parts", []):
        mt = part.get("mimeType", "")
        if mt == "text/plain":
            plain_parts.append(_b64decode_part(part))
        elif mt == "text/html":
            raw = _b64decode_part(part)
            html_parts.append(re.sub(r"<[^>]+>", " ", raw).strip())
        else:
            other_parts.append(_extract_text_body(part))

    return "\n".join(filter(None, plain_parts or html_parts or other_parts))


def _header(headers: list, name: str) -> str:
    for h in headers:
        if h.get("name", "").lower() == name.lower():
            return h.get("value", "")
    return ""


def fetch_weekly_reports(user_email: str, friday: date, saturday: date) -> list[dict]:
    """
    Search the manager's Gmail inbox for weekly-report emails sent on Friday
    or Saturday. Returns a list of dicts:
      { sender_name, sender_email, subject, date, body }
    One entry per unique sender (most-recent message wins on duplicates).
    """
    service = build("gmail", "v1", credentials=_credentials(user_email), cache_discovery=False)

    after_str  = friday.strftime("%Y/%m/%d")
    before_str = (saturday + timedelta(days=1)).strftime("%Y/%m/%d")
    query = f'subject:"{REPORT_SUBJECT_QUERY}" after:{after_str} before:{before_str}'
    log(f"  Gmail query: {query}")

    # Collect matching message stubs
    stubs: list[dict] = []
    page_token = None
    while len(stubs) < MAX_MESSAGES:
        resp = service.users().messages().list(
            userId="me",
            q=query,
            maxResults=min(100, MAX_MESSAGES - len(stubs)),
            pageToken=page_token,
        ).execute()
        stubs.extend(resp.get("messages", []))
        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    if not stubs:
        return []

    reports: list[dict] = []
    seen_senders: dict[str, bool] = {}

    for stub in stubs:
        try:
            msg = service.users().messages().get(
                userId="me",
                id=stub["id"],
                format="full",
            ).execute()
        except HttpError:
            continue

        payload = msg.get("payload", {})
        headers = payload.get("headers", [])

        sender_raw   = _header(headers, "From")
        subject      = _header(headers, "Subject")
        date_str     = _header(headers, "Date")

        # Parse "Display Name <email@domain>" format
        m = re.search(r"<([^>]+)>", sender_raw)
        sender_email = m.group(1).strip() if m else sender_raw.strip()
        sender_name  = sender_raw.split("<")[0].strip().strip('"') if "<" in sender_raw else sender_email

        # One report per sender (Gmail returns newest first)
        sender_key = sender_email.lower()
        if sender_key in seen_senders:
            continue
        seen_senders[sender_key] = True

        body = _extract_text_body(payload).strip()
        if not body:
            body = "(email body was empty or could not be decoded)"

        reports.append({
            "sender_name":  sender_name,
            "sender_email": sender_email,
            "subject":      subject,
            "date":         date_str,
            "body":         body,
        })

    return reports


# ── Claude AI ──────────────────────────────────────────────────────────────────

def sanitize_financial_data(report_body: str, sender_name: str) -> str:
    """
    Ask Claude to strip all sensitive financial data from one person's report,
    replacing each redacted item with [REDACTED]. Returns the cleaned text.
    """
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    prompt = f"""You are a business communications editor preparing a staff-wide weekly \
report. The section below was written by {sender_name} and contains sensitive financial \
information that must not be shared with the full team.

REMOVE and replace each instance with [REDACTED]:
  - Dollar amounts, revenue figures, cost/expense totals (e.g. $12,450, $1.2M)
  - Budget numbers, variances, margins, mark-ups, commissions
  - Specific financial projections, forecasts, or P&L data
  - Account balances, payroll figures, billing or invoice amounts
  - Any numerical financial metric that is commercially sensitive

KEEP intact:
  - Operational activities, project updates, task completions
  - Team interactions and meeting summaries
  - Progress descriptions that contain no dollar amounts or confidential metrics
  - Non-financial counts, dates, names, and general context

Do NOT add any preamble, explanation, or closing note — return ONLY the sanitized text.

--- ORIGINAL REPORT FROM {sender_name.upper()} ---
{report_body}
"""

    response = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=2000,
        messages=[{"role": "user", "content": prompt}],
    )
    return response.content[0].text.strip()


def consolidate_reports(
    reports: list[dict],
    week_label: str,
    manager_email: str,
    report_title: str = "CONSOLIDATED STAFF WEEKLY REPORT",
) -> str:
    """
    Ask Claude to consolidate all staff weekly reports into a single,
    readable summary the manager can review and optionally forward.
    """
    if not reports:
        return (
            f"{'=' * 60}\n"
            f"{report_title}\n"
            f"Week of {week_label}\n"
            f"{'=' * 60}\n\n"
            "No weekly report emails were found for this reporting period.\n"
        )

    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    formatted_inputs: list[str] = []
    for r in reports:
        formatted_inputs.append(
            f"FROM:    {r['sender_name']} <{r['sender_email']}>\n"
            f"SUBJECT: {r['subject']}\n"
            f"DATE:    {r['date']}\n"
            f"{'─' * 40}\n"
            f"{r['body']}"
        )
    staff_data = ("\n\n" + "=" * 60 + "\n\n").join(formatted_inputs)

    prompt = f"""You are helping a manager consolidate their team's weekly activity reports.

Below are {len(reports)} weekly report email(s) submitted by staff for the week of {week_label}.
Produce one well-organized consolidated report that the manager can review and optionally \
forward to the full team. Use ONLY the information present in the emails — do not invent, \
assume, or embellish. If a staff member's report is brief, faithfully summarize what was provided.

Output ONLY the report block below. No preamble, no closing commentary outside the report.

{'=' * 60}
{report_title}
Week of {week_label}
Compiled by: {manager_email}
Reports received: {len(reports)} staff member(s)
{'=' * 60}

EXECUTIVE SUMMARY
-----------------
[2–4 sentences covering the team's collective highlights and progress this week]

INDIVIDUAL STAFF UPDATES
------------------------
[Repeat this block for each staff member who submitted a report:]

[FULL NAME] — [email address]
Submitted: [date/day they sent their report]
  • [Key accomplishment or activity]
  • [Another notable item]
  • [Continue as needed — aim for 3–6 bullets per person]

CROSS-TEAM ACTION ITEMS & FOLLOW-UPS
--------------------------------------
• [Any commitments, open questions, or next steps that span team members]
• [Items that need manager attention or response]
• [List "None identified" if nothing cross-team was mentioned]

PARTICIPATION SUMMARY
---------------------
[List each submitter: Name (email) — submitted on DAY DATE]
{'=' * 60}

--- STAFF REPORT DATA ---

{staff_data}
"""

    response = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=3500,
        messages=[{"role": "user", "content": prompt}],
    )
    return response.content[0].text.strip()


# ── Report Delivery ────────────────────────────────────────────────────────────

def save_report(content: str, filename: str) -> Path:
    out_dir = Path(REPORT_OUTPUT_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / filename
    path.write_text(content, encoding="utf-8")
    return path


def email_report(content: str, subject: str, user_email: str):
    service = build("gmail", "v1", credentials=_credentials(user_email), cache_discovery=False)
    msg = MIMEMultipart()
    msg["From"]    = user_email
    msg["To"]      = user_email
    msg["Subject"] = subject
    msg.attach(MIMEText(content, "plain", "utf-8"))
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    service.users().messages().send(userId="me", body={"raw": raw}).execute()


# ── Validation & Logging ───────────────────────────────────────────────────────

def validate_env():
    errors = []
    if not USER_EMAIL:
        errors.append("USER_EMAIL is not set  (export USER_EMAIL=you@company.com)")
    if not ANTHROPIC_API_KEY:
        errors.append("ANTHROPIC_API_KEY is not set")
    if not Path(SERVICE_ACCOUNT_FILE).exists():
        errors.append(
            f"Service account file not found: {SERVICE_ACCOUNT_FILE!r}  "
            "(set GOOGLE_SERVICE_ACCOUNT_FILE to override)"
        )
    if errors:
        print("Configuration errors:")
        for e in errors:
            print(f"  ✗  {e}")
        sys.exit(1)


def log(msg: str):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


# ── Main ───────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description=(
            "Consolidate staff weekly-report emails into two reports:\n"
            "  Report 1 — full consolidated (manager copy)\n"
            "  Report 2 — sanitized for staff distribution (financial data redacted)"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--date", metavar="YYYY-MM-DD",
        help="Anchor date for the report window (uses containing or most-recent Fri). "
             "Default: today.",
    )
    parser.add_argument(
        "--no-email", action="store_true",
        help="Skip emailing the reports to the manager.",
    )
    parser.add_argument(
        "--no-save", action="store_true",
        help="Skip saving reports to disk.",
    )
    args = parser.parse_args()

    validate_env()

    # Determine reporting window
    if args.date:
        try:
            anchor = date.fromisoformat(args.date)
        except ValueError:
            print(f"Invalid date: {args.date!r}. Expected YYYY-MM-DD.")
            sys.exit(1)
        friday, saturday = get_report_window(anchor)
    else:
        friday, saturday = get_report_window()

    week_label = f"{friday.strftime('%B %d')} – {saturday.strftime('%B %d, %Y')}"
    log(f"Reporting window : {friday.strftime('%A %Y-%m-%d')} → {saturday.strftime('%A %Y-%m-%d')}")
    log(f"Manager inbox    : {USER_EMAIL}")
    log(f"Financial sender : {FINANCIAL_SENDER}  (financial data redacted in Report 2)")

    # ── Step 1: fetch emails ──────────────────────────────────────────────────
    log("Searching for weekly report emails …")
    reports = fetch_weekly_reports(USER_EMAIL, friday, saturday)
    log(f"  → {len(reports)} report(s) found")

    if not reports:
        log("No weekly reports found. Nothing to consolidate.")
        log(f"  Tip: subject search phrase is '{REPORT_SUBJECT_QUERY}' — "
            "set REPORT_SUBJECT_QUERY env var to adjust.")
        sys.exit(0)

    for r in reports:
        log(f"  ✓  {r['sender_name']} <{r['sender_email']}>  —  {r['subject'][:65]}")

    # ── Step 2: sanitize Caleigh's financial data (for Report 2) ─────────────
    financial_key = FINANCIAL_SENDER.lower()
    caleigh_found = any(r["sender_email"].lower() == financial_key for r in reports)

    if caleigh_found:
        log(f"Sanitizing financial data from {FINANCIAL_SENDER} for staff distribution copy …")

    sanitized_reports: list[dict] = []
    for r in reports:
        if r["sender_email"].lower() == financial_key:
            clean_body = sanitize_financial_data(r["body"], r["sender_name"])
            sanitized_r = {**r, "body": clean_body}
            sanitized_reports.append(sanitized_r)
        else:
            sanitized_reports.append(r)

    # ── Step 3: generate Report 1 (full) ─────────────────────────────────────
    log("Generating Report 1 — Full Consolidated Report (Claude) …")
    full_report = consolidate_reports(
        reports,
        week_label,
        USER_EMAIL,
        report_title="CONSOLIDATED STAFF WEEKLY REPORT  ·  MANAGER COPY (CONFIDENTIAL)",
    )

    # ── Step 4: generate Report 2 (sanitized) ────────────────────────────────
    log("Generating Report 2 — Staff Distribution Report (Claude) …")
    staff_report = consolidate_reports(
        sanitized_reports,
        week_label,
        USER_EMAIL,
        report_title="CONSOLIDATED STAFF WEEKLY REPORT  ·  TEAM DISTRIBUTION COPY",
    )

    date_tag = friday.strftime("%Y-%m-%d")

    # ── Step 5: save ──────────────────────────────────────────────────────────
    if not args.no_save:
        p1 = save_report(full_report,  f"staff_report_full_{date_tag}.txt")
        p2 = save_report(staff_report, f"staff_report_sanitized_{date_tag}.txt")
        log(f"Saved Report 1 (full)      → {p1}")
        log(f"Saved Report 2 (sanitized) → {p2}")

    # ── Step 6: email ─────────────────────────────────────────────────────────
    if not args.no_email:
        email_report(
            full_report,
            f"[MANAGER ONLY — CONFIDENTIAL] Staff Weekly Reports · {week_label}",
            USER_EMAIL,
        )
        log(f"Emailed Report 1 (full)      → {USER_EMAIL}")

        email_report(
            staff_report,
            f"Team Weekly Update · {week_label}",
            USER_EMAIL,
        )
        log(f"Emailed Report 2 (sanitized) → {USER_EMAIL}")

    # ── Print both reports ────────────────────────────────────────────────────
    divider = "\n" + "=" * 62 + "\n"
    print(divider)
    print("REPORT 1 — FULL CONSOLIDATED  (MANAGER / CONFIDENTIAL COPY)")
    print("=" * 62)
    print(full_report)
    print(divider)
    print("REPORT 2 — STAFF DISTRIBUTION  (FINANCIAL DATA REDACTED)")
    print("=" * 62)
    print(staff_report)
    print()


if __name__ == "__main__":
    main()
