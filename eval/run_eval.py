"""Run the 30-question evaluation.

For each question, the model's SQL is executed and its result rows are compared
with the result of a hand-written gold query (execution accuracy).

Usage (from the project folder, with OPENAI_API_KEY in .env):
    python eval/run_eval.py                    # main 30-question set, one-shot
    python eval/run_eval.py heldout            # 10 held-out questions, one-shot
    python eval/run_eval.py --agent            # main set, agent version (agent.py)
    python eval/run_eval.py heldout --agent    # held-out set, agent version
    python eval/run_eval.py --hybrid           # agent + table map in the prompt
    python eval/run_eval.py --runs 3           # repeat 3 times and average (any mode)
    python eval/run_eval.py nyc311             # NYC 311 questions (uses nyc311.db)
    python eval/run_eval.py nyc311 --gold      # only print the gold answers, no API calls
    python eval/run_eval.py crashes            # NYC crash questions (uses nyc_crashes.db)
"""
import csv
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

# Some question sets run against their own database. This has to be decided
# before nl2sql is imported, because it reads TALKTODATA_DB at import time.
SET_DATABASES = {"nyc311": "nyc311.db", "crashes": "nyc_crashes.db"}
_set_arg = next((a for a in sys.argv[1:] if not a.startswith("--") and not a.isdigit()), "")
for _prefix, _db in SET_DATABASES.items():
    if _set_arg.startswith(_prefix):
        os.environ.setdefault("TALKTODATA_DB", _db)

from nl2sql import DB_PATH, MODEL, UnsafeQueryError, generate_sql, run_query  # noqa: E402
from agent import agent_generate_sql  # noqa: E402

EVAL_DIR = ROOT / "eval"


NUMBER = re.compile(r"^-?\d+(\.\d+)?$")


def normalize(value):
    """Make equal values compare equal: numbers are rounded to 2 decimals, and a
    number stored as text ('09') matches the same number (9)."""
    if value is None:
        return "NULL"
    if isinstance(value, str) and NUMBER.match(value.strip()):
        value = float(value)
    if isinstance(value, (int, float)):
        return f"{round(float(value), 2):g}"
    return str(value).strip()


def row_values(row):
    return Counter(normalize(v) for v in row.values())


def results_match(gold_rows, pred_rows):
    """Same number of rows, and every gold row's values appear in a distinct
    predicted row. Column names, column order and row order are ignored, and
    extra columns in the prediction (e.g. an added count or id) are allowed."""
    if len(gold_rows) != len(pred_rows):
        return False
    remaining = [row_values(r) for r in pred_rows]
    for g in (row_values(r) for r in gold_rows):
        for i, p in enumerate(remaining):
            if not (g - p):  # all gold values present in this predicted row
                del remaining[i]
                break
        else:
            return False
    return True


def evaluate(questions, mode):
    """Run every question once. Returns one record per question."""
    results = []
    for q in questions:
        # alt_gold_sql: other answers that are also correct (e.g. a borough
        # breakdown with or without the 'Unspecified' row).
        gold_results = [run_query(g)[1] for g in [q["gold_sql"], *q.get("alt_gold_sql", [])]]
        record = {"id": q["id"], "difficulty": q["difficulty"], "question": q["question"],
                  "generated_sql": "", "status": "", "correct": False, "steps": 0}
        try:
            if mode == "one-shot":
                sql = generate_sql(q["question"])
            else:
                sql, steps = agent_generate_sql(q["question"], hybrid=(mode == "hybrid"))
                record["steps"] = len(steps)
            record["generated_sql"] = sql
            _, pred_rows = run_query(sql)
            record["correct"] = any(results_match(g, pred_rows) for g in gold_results)
            record["status"] = "ok" if record["correct"] else "wrong result"
        except UnsafeQueryError as e:
            record["status"] = f"blocked: {e}"
        except Exception as e:
            record["status"] = f"error: {e}"

        mark = "PASS" if record["correct"] else "FAIL"
        print(f"[{mark}] #{q['id']:>3} ({q['difficulty']}) {q['question']}")
        if not record["correct"]:
            print(f"        {record['status']}\n        SQL: {record['generated_sql']}")
        results.append(record)
    return results


def main():
    argv = sys.argv[1:]
    runs = 1
    if "--runs" in argv:
        i = argv.index("--runs")
        runs = int(argv[i + 1])
        del argv[i:i + 2]
    names = [a for a in argv if not a.startswith("--")]
    set_name = names[0] if names else "questions"
    mode = "hybrid" if "--hybrid" in argv else "agent" if "--agent" in argv else "one-shot"
    if not DB_PATH.exists():
        raise SystemExit(f"Database not found: {DB_PATH}. Build it first with "
                         "load_311.py (NYC 311) or load_crashes.py (NYC crashes).")
    suffix = ("" if set_name == "questions" else f"_{set_name}")
    suffix += "" if mode == "one-shot" else f"_{mode}"
    suffix += "" if runs == 1 else f"_x{runs}"
    questions = json.loads((EVAL_DIR / f"{set_name}.json").read_text())

    if "--gold" in argv:   # check the gold answers on the real data before spending API calls
        for q in questions:
            columns, rows = run_query(q["gold_sql"])
            print(f"#{q['id']} {q['question']}\n    {len(rows)} row(s): {rows[:5]}")
        return

    all_results = []
    for run in range(1, runs + 1):
        if runs > 1:
            print(f"\n=== Run {run}/{runs} ===")
        for r in evaluate(questions, mode):
            all_results.append({"run": run, **r})

    with open(EVAL_DIR / f"results{suffix}.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=all_results[0].keys())
        writer.writeheader()
        writer.writerows(all_results)

    n = len(questions)
    per_run = [sum(r["correct"] for r in all_results if r["run"] == k) for k in range(1, runs + 1)]
    mean = sum(per_run) / runs
    lines = [
        f"# Evaluation results ({set_name}, {mode})",
        "",
        f"- Model: `{MODEL}`",
        f"- Mode: {mode}",
        f"- Run: {datetime.now():%Y-%m-%d %H:%M}",
    ]
    if mode != "one-shot":
        avg_steps = sum(r["steps"] for r in all_results) / len(all_results)
        lines.append(f"- Average tool calls per question: {avg_steps:.1f}")
    if runs > 1:
        lines.append(f"- Runs: {runs} (scores: {', '.join(str(s) for s in per_run)})")
        lines.append(f"- **Average: {mean:.1f}/{n} ({mean / n:.0%})**")
    else:
        lines.append(f"- **Overall: {per_run[0]}/{n} ({per_run[0] / n:.0%})**")
    header = "Correct (all runs combined)" if runs > 1 else "Correct"
    lines += ["", f"| Difficulty | {header} |", "|---|---|"]
    for level in ("easy", "medium", "hard"):
        subset = [r for r in all_results if r["difficulty"] == level]
        ok = sum(r["correct"] for r in subset)
        lines.append(f"| {level} | {ok}/{len(subset)} |")

    failed = {}
    for r in all_results:
        if not r["correct"]:
            failed.setdefault(r["id"], [r["question"], 0, r["status"]])[1] += 1
    if failed:
        lines += ["", "## Failures", ""]
        for qid, (question, count, status) in failed.items():
            times = f" (failed {count}/{runs} runs)" if runs > 1 else f" ({status})"
            lines.append(f"- #{qid} {question}{times}")
    (EVAL_DIR / f"RESULTS{suffix}.md").write_text("\n".join(lines) + "\n")

    summary = (f"Average {mean:.1f}/{n} over {runs} runs ({per_run})" if runs > 1
               else f"Overall: {per_run[0]}/{n} correct")
    print(f"\n{summary}. Details in eval/results{suffix}.csv and eval/RESULTS{suffix}.md")

if __name__ == "__main__":
    main()
