#!/usr/bin/env python3
"""
Atlas — Priority Dashboard (Flask app)
======================================
Serves an interactive priority/to-do dashboard for executive assistant "Atlas"
and provides the backend for two actions:

    • Complete  — toggle a task done (red-lines it in the UI)
    • Delegate  — assign people + a due date, then notify them via
                  Slack/email (see notifications.py)

The app runs and is fully demoable WITHOUT any Google/Slack/Anthropic
credentials: notifications degrade gracefully to "skipped".

Run:
    python app.py
    open http://localhost:5000
"""

import json
import os
import shutil
import threading
from datetime import datetime

from flask import Flask, jsonify, render_template, request

from notifications import Notifier

# Load .env if python-dotenv is available (optional).
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
TASKS_FILE = os.path.join(DATA_DIR, "tasks.json")
TASKS_SEED_FILE = os.path.join(DATA_DIR, "tasks.seed.json")
PEOPLE_FILE = os.path.join(DATA_DIR, "people.json")

app = Flask(__name__)

# Serialize read-modify-write cycles; single-user app so a lock is plenty.
_file_lock = threading.Lock()


# ── Data helpers ─────────────────────────────────────────────────────────────

def _read_json(path: str):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _write_json(path: str, payload) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, ensure_ascii=False)


def load_tasks() -> list:
    """Return runtime tasks, seeding data/tasks.json on first run."""
    if not os.path.exists(TASKS_FILE):
        os.makedirs(DATA_DIR, exist_ok=True)
        shutil.copyfile(TASKS_SEED_FILE, TASKS_FILE)
    return _read_json(TASKS_FILE)


def save_tasks(tasks: list) -> None:
    _write_json(TASKS_FILE, tasks)


def load_people() -> list:
    return _read_json(PEOPLE_FILE)


def _find_task(tasks: list, task_id: str):
    for task in tasks:
        if task.get("id") == task_id:
            return task
    return None


# ── Routes ───────────────────────────────────────────────────────────────────

@app.route("/")
def dashboard():
    return render_template("dashboard.html", today=datetime.now().strftime("%A, %B %d, %Y"))


@app.route("/api/tasks", methods=["GET"])
def api_tasks():
    with _file_lock:
        tasks = load_tasks()
    people = load_people()
    return jsonify({"tasks": tasks, "people": people})


@app.route("/api/tasks/<task_id>/complete", methods=["POST"])
def api_complete(task_id):
    body = request.get_json(silent=True) or {}
    completed = bool(body.get("completed", True))

    with _file_lock:
        tasks = load_tasks()
        task = _find_task(tasks, task_id)
        if task is None:
            return jsonify({"error": "task not found"}), 404
        task["completed"] = completed
        save_tasks(tasks)

    return jsonify(task)


@app.route("/api/tasks/<task_id>/delegate", methods=["POST"])
def api_delegate(task_id):
    body = request.get_json(silent=True) or {}
    assignee_ids = body.get("assignee_ids", [])
    due_date = body.get("due_date")

    people = load_people()
    people_by_id = {p["id"]: p for p in people}
    assignees = [people_by_id[pid] for pid in assignee_ids if pid in people_by_id]

    with _file_lock:
        tasks = load_tasks()
        task = _find_task(tasks, task_id)
        if task is None:
            return jsonify({"error": "task not found"}), 404
        task["assignees"] = [
            {"id": p["id"], "name": p["name"], "email": p["email"]} for p in assignees
        ]
        task["due_date"] = due_date
        task["delegated"] = bool(assignees)
        save_tasks(tasks)

    # Notify each assignee (never crashes; degrades to "skipped").
    notifier = Notifier()
    all_names = [p["name"] for p in assignees]
    notifications = []
    for person in assignees:
        result = notifier.notify_delegation(person, task, all_names, due_date)
        notifications.append({
            "person": person["name"],
            "channel": result["channel"],
            "status": result["status"],
            "detail": result["detail"],
        })

    return jsonify({"task": task, "notifications": notifications})


if __name__ == "__main__":
    app.run(port=5000, debug=True)
