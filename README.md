# Atlas — Priority Dashboard

An interactive priority / to-do dashboard for the executive assistant **Atlas**.
It surfaces the executive's most important open tasks as cards, and lets the
assistant act on them with two clicks:

- **Complete** — toggle a task done. Completed tasks are *red-lined* (struck
  through and dimmed) and the state persists to the backend.
- **Delegate** — assign one or more people and a due date, then automatically
  notify each assignee via Slack (with an email fallback).

The dashboard also ships with a companion weekly Gmail + Google Chat summary
generator (`weekly_summary.py`) and an optional task refresher
(`generate_priorities.py`) that ties the dashboard to real inbox activity.

> The app runs and is fully demoable **without any Google, Slack, or Anthropic
> credentials** — notifications simply report "not configured" and the
> assignment is still saved.

## Install

```bash
pip install -r requirements.txt
```

## Run

```bash
python app.py
```

Then open <http://localhost:5000>.

On first run the app seeds a mutable copy of the task list at
`data/tasks.json` from `data/tasks.seed.json`. That runtime file is
git-ignored, so demo edits never get committed. Delete it to reset to the
seed list.

## The two actions

| Action    | What happens |
|-----------|--------------|
| Complete  | `POST /api/tasks/<id>/complete` flips `completed`; the card is red-lined. Toggle again to restore. |
| Delegate  | `POST /api/tasks/<id>/delegate` saves assignees + due date, then notifies each assignee. |

## How notifications resolve

For each assignee, `notifications.py` tries channels in order and stops at the
first that succeeds:

1. **Slack bot** — if `SLACK_BOT_TOKEN` is set, posts via `chat.postMessage`.
   If the person's `slack_id` is an `@handle`, it posts to
   `SLACK_DEFAULT_CHANNEL` and `@mentions` them.
2. **Slack webhook** — if only `SLACK_WEBHOOK_URL` is set, posts to the webhook.
3. **Email** — if a Google service account is configured (see below) and the
   person has an email, sends via the Gmail API (reusing the same
   service-account send path as `weekly_summary.py`).
4. **Skipped** — if nothing is configured, the assignment is saved and the UI
   shows "Slack/email not configured — assignment saved."

Every external call is wrapped so a failure can never crash the request; it is
reported as a per-person `status` of `sent`, `skipped`, or `error`.

## Environment variables

Copy `.env.example` to `.env` and fill in what you need. All are optional for
the dashboard itself.

| Variable | Purpose |
|----------|---------|
| `SLACK_BOT_TOKEN` | Slack bot token (`xoxb-...`); enables `chat.postMessage`. |
| `SLACK_WEBHOOK_URL` | Incoming webhook; used only if no bot token. |
| `SLACK_DEFAULT_CHANNEL` | Channel for bot posts when a `slack_id` is an `@handle` (default `#atlas-tasks`). |
| `NOTIFY_DRY_RUN` | Set to `1` to log notifications instead of sending (safe for demos/CI). |
| `USER_EMAIL` | Google Workspace address used as the email sender. |
| `GOOGLE_SERVICE_ACCOUNT_FILE` | Service-account JSON for the Gmail email fallback. |
| `ANTHROPIC_API_KEY` | Used only by the optional task refresher. |

## Refreshing tasks from real data (optional)

```bash
python generate_priorities.py
```

This reuses the Gmail + Google Chat pipeline from `weekly_summary.py`, asks
Claude to distill a prioritized to-do list, and overwrites `data/tasks.json`.
If credentials are missing it prints a note and exits cleanly, leaving the seed
tasks in place.

## Data files

- `data/people.json` — contacts (name, email, Slack id). Tracked in git.
- `data/tasks.seed.json` — starter task list. Tracked in git.
- `data/tasks.json` — mutable runtime copy. Git-ignored; created on first run.
