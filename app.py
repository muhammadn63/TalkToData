import os
import sqlite3
import threading
import time
from collections import defaultdict, deque
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

load_dotenv()

from agent import agent_generate_sql  # noqa: E402
from nl2sql import UnsafeQueryError, run_query  # noqa: E402

BASE_DIR = Path(__file__).resolve().parent
app = Flask(__name__)

# Databases the app can answer questions about. For each one the first file that
# exists is used: the full local database, or the slimmer copy in demo_data/
# (built by make_demo_dbs.py) that is included in the repo.
DATABASES = {
    "nyc_crashes": {
        "label": "NYC motor vehicle crashes (NYPD, 2025)",
        "files": ["nyc_crashes.db", "demo_data/nyc_crashes.db"],
        "examples": [
            "Which borough had the most crashes?",
            "What are the 5 most common contributing factors, not counting 'Unspecified' or 'Does Not Apply'?",
            "Which hour of the day has the most crashes that injured a cyclist?",
            "How many pedestrians were killed in each borough?",
        ],
    },
    "nyc311": {
        "label": "NYC 311 service requests (August 2026)",
        "files": ["nyc311.db", "demo_data/nyc311.db"],
        "examples": [
            "What are the 10 most common complaint types?",
            "Which agency takes the longest to close requests, on average in hours?",
            "How many noise complaints were there in each borough?",
            "Which day had the most requests?",
        ],
    },
    "chinook": {
        "label": "Chinook music store (sample business data)",
        "files": ["chinook.db"],
        "examples": [
            "Who are the top 5 customers by total spend?",
            "Which genre has generated the most revenue?",
            "What is the monthly revenue for 2023?",
            "Which sales agent generated the most total sales?",
        ],
    },
}


def available_databases():
    found = {}
    for key, info in DATABASES.items():
        for name in info["files"]:
            path = BASE_DIR / name
            if path.exists():
                found[key] = {**info, "path": path}
                break
    return found


AVAILABLE = available_databases()

# --- Question limits -----------------------------------------------------------
# Each question costs a few model calls, so the number of questions is capped to
# keep the API bill predictable. Kept in memory: fine for a single small server.
MAX_QUESTION_CHARS = 300
MAX_ROWS_RETURNED = 200
PER_VISITOR_PER_HOUR = int(os.environ.get("DEMO_PER_VISITOR_PER_HOUR", "15"))
PER_DAY_TOTAL = int(os.environ.get("DEMO_PER_DAY_TOTAL", "300"))

_lock = threading.Lock()
_visitor_times = defaultdict(deque)
_day = {"date": time.strftime("%Y-%m-%d"), "count": 0}


def visitor_id():
    # Behind a hosting proxy the real address is the first one in X-Forwarded-For.
    forwarded = request.headers.get("X-Forwarded-For", "")
    return forwarded.split(",")[0].strip() or request.remote_addr or "unknown"


def check_limits(visitor):
    """Return an error message if this request is over a limit, else None."""
    now = time.time()
    with _lock:
        today = time.strftime("%Y-%m-%d")
        if _day["date"] != today:
            _day.update(date=today, count=0)
        if _day["count"] >= PER_DAY_TOTAL:
            return "The demo has reached today's question limit. Please try again tomorrow."
        times = _visitor_times[visitor]
        while times and now - times[0] > 3600:
            times.popleft()
        if len(times) >= PER_VISITOR_PER_HOUR:
            return (f"You've asked {PER_VISITOR_PER_HOUR} questions in the last hour. "
                    "Please wait a bit and try again.")
        times.append(now)
        _day["count"] += 1
    return None


# --- Routes -------------------------------------------------------------------

@app.route("/")
def index():
    databases = [{"key": k, "label": v["label"], "examples": v["examples"]}
                 for k, v in AVAILABLE.items()]
    return render_template("index.html", databases=databases)


@app.route("/generate-and-run", methods=["POST"])
def generate_and_run():
    data = request.get_json(silent=True) or {}
    question = (data.get("question") or "").strip()
    db_key = data.get("database") or next(iter(AVAILABLE), "")
    if not question:
        return jsonify({"error": "Question is required"}), 400
    if len(question) > MAX_QUESTION_CHARS:
        return jsonify({"error": f"Please keep questions under {MAX_QUESTION_CHARS} characters."}), 400
    if db_key not in AVAILABLE:
        return jsonify({"error": "Unknown database."}), 400

    limit_error = check_limits(visitor_id())
    if limit_error:
        return jsonify({"error": limit_error}), 429

    db_path = AVAILABLE[db_key]["path"]

    # 1. The hybrid agent looks up what it needs, tests its query and submits it.
    try:
        sql, steps = agent_generate_sql(question, hybrid=True, db_path=db_path)
    except Exception as e:
        app.logger.exception("AI generation failed")
        return jsonify({"error": f"AI generation failed: {type(e).__name__}"}), 500
    if not sql:
        return jsonify({"error": "Couldn't write a query for that question. Try rephrasing it."}), 422

    # 2. Run it read-only. The database itself rejects any write.
    try:
        columns, rows = run_query(sql, db_path)
    except UnsafeQueryError as e:
        return jsonify({"sql": sql, "error": f"Blocked: {e}"}), 403
    except sqlite3.OperationalError as e:
        msg = str(e)
        if "readonly" in msg or "read-only" in msg:
            return jsonify({"sql": sql, "error": "Blocked: this interface is read-only."}), 403
        return jsonify({"sql": sql, "error": f"Database error: {msg}"}), 400
    except Exception as e:
        return jsonify({"sql": sql, "error": f"Database error: {e}"}), 400

    return jsonify({
        "sql": sql,
        "columns": columns,
        "data": rows[:MAX_ROWS_RETURNED],
        "total_rows": len(rows),
        "steps": [name for name, _ in steps],
    })


if __name__ == "__main__":
    # Debug is off unless you run with FLASK_DEBUG=1
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", port=5001)
