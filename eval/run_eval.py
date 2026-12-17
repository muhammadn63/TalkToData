"""Run the 30-question evaluation.

For each question, the model's SQL is executed and its result rows are compared
with the result of a hand-written gold query (execution accuracy).

Usage (from the project folder, with OPENAI_API_KEY in .env):
    python eval/run_eval.py                    # main 30-question set, one-shot
    python eval/run_eval.py heldout            # 10 held-out questions, one-shot
    python eval/run_eval.py --agent            # main set, agent version (agent.py)
    python eval/run_eval.py heldout --agent    # held-out set, agent version
"""
import csv
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

from nl2sql import MODEL, UnsafeQueryError, generate_sql, run_query  # noqa: E402
from agent import agent_generate_sql  # noqa: E402

EVAL_DIR = ROOT / "eval"


def normalize(value):
    if isinstance(value, float):
        return f"{round(value, 2):g}"
    if value is None:
        return "NULL"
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


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    use_agent = "--agent" in sys.argv
    set_name = args[0] if args else "questions"
    suffix = ("" if set_name == "questions" else f"_{set_name}") + ("_agent" if use_agent else "")
    mode = "agent" if use_agent else "one-shot"
    questions = json.loads((EVAL_DIR / f"{set_name}.json").read_text())
    results = []

    for q in questions:
        _, gold_rows = run_query(q["gold_sql"])
        record = {"id": q["id"], "difficulty": q["difficulty"], "question": q["question"],
                  "generated_sql": "", "status": "", "correct": False, "steps": 0}
        try:
            if use_agent:
                sql, steps = agent_generate_sql(q["question"])
                record["steps"] = len(steps)
            else:
                sql = generate_sql(q["question"])
            record["generated_sql"] = sql
            _, pred_rows = run_query(sql)
            record["correct"] = results_match(gold_rows, pred_rows)
            record["status"] = "ok" if record["correct"] else "wrong result"
        except UnsafeQueryError as e:
            record["status"] = f"blocked: {e}"
        except Exception as e:
            record["status"] = f"error: {e}"

        mark = "PASS" if record["correct"] else "FAIL"
        print(f"[{mark}] #{q['id']:>2} ({q['difficulty']}) {q['question']}")
        if not record["correct"]:
            print(f"        {record['status']}\n        SQL: {record['generated_sql']}")
        results.append(record)

    with open(EVAL_DIR / f"results{suffix}.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=results[0].keys())
        writer.writeheader()
        writer.writerows(results)

    total = sum(r["correct"] for r in results)
    lines = [
        f"# Evaluation results ({set_name}, {mode})",
        "",
        f"- Model: `{MODEL}`",
        f"- Mode: {mode}",
        f"- Run: {datetime.now():%Y-%m-%d %H:%M}",
        f"- **Overall: {total}/{len(results)} ({total / len(results):.0%})**",
        "",
        "| Difficulty | Correct |",
        "|---|---|",
    ]
    if use_agent:
        avg_steps = sum(r["steps"] for r in results) / len(results)
        lines.insert(5, f"- Average tool calls per question: {avg_steps:.1f}")
    for level in ("easy", "medium", "hard"):
        subset = [r for r in results if r["difficulty"] == level]
        ok = sum(r["correct"] for r in subset)
        lines.append(f"| {level} | {ok}/{len(subset)} |")
    failures = [r for r in results if not r["correct"]]
    if failures:
        lines += ["", "## Failures", ""]
        for r in failures:
            lines.append(f"- #{r['id']} {r['question']} ({r['status']})")
    (EVAL_DIR / f"RESULTS{suffix}.md").write_text("\n".join(lines) + "\n")

    print(f"\nOverall: {total}/{len(results)} correct. "
          f"Details in eval/results{suffix}.csv and eval/RESULTS{suffix}.md")


if __name__ == "__main__":
    main()
