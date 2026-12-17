import os
import sqlite3

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

load_dotenv()

from nl2sql import UnsafeQueryError, generate_sql, run_query  # noqa: E402

app = Flask(__name__)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/generate-and-run", methods=["POST"])
def generate_and_run():
    data = request.get_json(silent=True) or {}
    question = (data.get("question") or "").strip()
    if not question:
        return jsonify({"error": "Question is required"}), 400

    # 1. Ask the model for SQL
    try:
        sql = generate_sql(question)
    except Exception as e:
        return jsonify({"error": f"AI generation failed: {e}"}), 500

    # 2. Run it read-only. The database itself rejects any write.
    try:
        columns, rows = run_query(sql)
    except UnsafeQueryError as e:
        return jsonify({"sql": sql, "error": f"Blocked: {e}"}), 403
    except sqlite3.OperationalError as e:
        msg = str(e)
        if "readonly" in msg or "read-only" in msg:
            return jsonify({"sql": sql, "error": "Blocked: this interface is read-only."}), 403
        return jsonify({"sql": sql, "error": f"Database error: {msg}"}), 400
    except Exception as e:
        return jsonify({"sql": sql, "error": f"Database error: {e}"}), 400

    return jsonify({"sql": sql, "columns": columns, "data": rows})


if __name__ == "__main__":
    # Debug is off unless you run with FLASK_DEBUG=1
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", port=5001)
