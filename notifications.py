#!/usr/bin/env python3
"""
Notifications for the Atlas Priority Dashboard
==============================================
Sends delegation notices to people via Slack (bot token or webhook) with an
email fallback through the Gmail API. Every external call is wrapped so a
failure degrades gracefully instead of crashing the request.

Resolution order for each person:
    Slack bot token  →  Slack webhook  →  Gmail email  →  skipped

Environment variables:
    SLACK_BOT_TOKEN         Slack bot token (xoxb-...). Enables chat.postMessage.
    SLACK_WEBHOOK_URL       Incoming webhook URL (used if no bot token).
    SLACK_DEFAULT_CHANNEL   Channel for bot posts when a person's slack_id is an
                            @handle (default: #atlas-tasks).
    NOTIFY_DRY_RUN          If "1"/"true", log intent and return "skipped" without
                            performing any network calls (safe for tests/CI).
    GOOGLE_SERVICE_ACCOUNT_FILE / USER_EMAIL
                            Reused from weekly_summary.py for the Gmail fallback.
"""

import os


def _dry_run_enabled() -> bool:
    return os.getenv("NOTIFY_DRY_RUN", "0").strip().lower() in ("1", "true", "yes")


class Notifier:
    """Delivers delegation notifications with graceful degradation."""

    SLACK_POST_URL = "https://slack.com/api/chat.postMessage"

    def __init__(self):
        self.slack_bot_token = os.getenv("SLACK_BOT_TOKEN", "").strip()
        self.slack_webhook_url = os.getenv("SLACK_WEBHOOK_URL", "").strip()
        self.slack_default_channel = os.getenv("SLACK_DEFAULT_CHANNEL", "#atlas-tasks").strip()
        self.service_account_file = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "service-account.json")
        self.sender_email = os.getenv("USER_EMAIL", "").strip()

    # ── Public API ───────────────────────────────────────────────────────────

    def notify_delegation(self, person: dict, task: dict, all_assignee_names: list, due_date: str) -> dict:
        """Notify one person that a task was delegated to them.

        Tries Slack first, then email. Returns
        {channel, status, detail} where status is one of
        "sent", "skipped", or "error".
        """
        others = [n for n in all_assignee_names if n != person.get("name")]
        also = ", ".join(others) if others else "no one else"
        due = due_date or "no date set"
        message = (
            f"📋 New task delegated to you by Atlas (on behalf of Buck): "
            f"'{task.get('title', 'Untitled')}'. Due {due}. "
            f"Also assigned: {also}."
        )

        result = self._send_slack(person, message)
        if result["status"] == "sent":
            return result

        email_result = self._send_email(person, task, message)
        if email_result["status"] == "sent":
            return email_result

        # Prefer surfacing an actual error over a bland "skipped".
        for candidate in (result, email_result):
            if candidate["status"] == "error":
                return candidate
        return email_result if email_result["status"] != "skipped" else result

    # ── Slack ────────────────────────────────────────────────────────────────

    def _send_slack(self, person: dict, message: str) -> dict:
        slack_id = (person.get("slack_id") or "").strip()

        if _dry_run_enabled():
            print(f"[notify][dry-run] Slack → {slack_id or person.get('name')}: {message}")
            return {"channel": "slack", "status": "skipped", "detail": "dry-run"}

        if self.slack_bot_token:
            return self._send_slack_bot(slack_id, message)
        if self.slack_webhook_url:
            return self._send_slack_webhook(message)
        return {"channel": "slack", "status": "skipped", "detail": "Slack not configured"}

    def _send_slack_bot(self, slack_id: str, message: str) -> dict:
        import requests

        # An "@handle" is not a channel id, so post to the default channel and
        # @mention the person in the text instead.
        if slack_id.startswith("@"):
            channel = self.slack_default_channel
            text = f"{slack_id} {message}"
        elif slack_id:
            channel = slack_id
            text = message
        else:
            channel = self.slack_default_channel
            text = message

        try:
            resp = requests.post(
                self.SLACK_POST_URL,
                headers={
                    "Authorization": f"Bearer {self.slack_bot_token}",
                    "Content-Type": "application/json; charset=utf-8",
                },
                json={"channel": channel, "text": text},
                timeout=10,
            )
            data = resp.json()
            if data.get("ok"):
                return {"channel": "slack", "status": "sent", "detail": f"posted to {channel}"}
            return {"channel": "slack", "status": "error", "detail": data.get("error", "unknown Slack error")}
        except Exception as exc:  # noqa: BLE001 - never crash the request
            return {"channel": "slack", "status": "error", "detail": str(exc)}

    def _send_slack_webhook(self, message: str) -> dict:
        import requests

        try:
            resp = requests.post(self.slack_webhook_url, json={"text": message}, timeout=10)
            if resp.status_code == 200:
                return {"channel": "slack", "status": "sent", "detail": "posted via webhook"}
            return {"channel": "slack", "status": "error", "detail": f"webhook HTTP {resp.status_code}"}
        except Exception as exc:  # noqa: BLE001 - never crash the request
            return {"channel": "slack", "status": "error", "detail": str(exc)}

    # ── Email (Gmail API fallback) ─────────────────────────────────────────────

    def _send_email(self, person: dict, task: dict, message: str) -> dict:
        recipient = (person.get("email") or "").strip()
        if not recipient:
            return {"channel": "email", "status": "skipped", "detail": "no email address"}

        if _dry_run_enabled():
            print(f"[notify][dry-run] Email → {recipient}: {message}")
            return {"channel": "email", "status": "skipped", "detail": "dry-run"}

        if not os.path.exists(self.service_account_file) or not self.sender_email:
            return {"channel": "email", "status": "skipped", "detail": "Gmail not configured"}

        try:
            import base64
            from email.mime.text import MIMEText

            from google.oauth2 import service_account
            from googleapiclient.discovery import build

            scopes = ["https://www.googleapis.com/auth/gmail.send"]
            creds = service_account.Credentials.from_service_account_file(
                self.service_account_file, scopes=scopes
            ).with_subject(self.sender_email)
            service = build("gmail", "v1", credentials=creds, cache_discovery=False)

            mime = MIMEText(message, "plain", "utf-8")
            mime["From"] = self.sender_email
            mime["To"] = recipient
            mime["Subject"] = f"New task delegated to you: {task.get('title', 'Untitled')}"
            raw = base64.urlsafe_b64encode(mime.as_bytes()).decode()

            service.users().messages().send(userId="me", body={"raw": raw}).execute()
            return {"channel": "email", "status": "sent", "detail": f"emailed {recipient}"}
        except Exception as exc:  # noqa: BLE001 - never crash the request
            return {"channel": "email", "status": "error", "detail": str(exc)}
