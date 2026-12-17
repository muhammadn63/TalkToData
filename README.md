# TalkToData

Ask questions about a database in plain English. TalkToData turns the question into SQL with an LLM, runs it safely against the database, and shows the result as a table and an automatic chart.

**Example:** *"Who are the top 5 customers by total spend?"* produces

```sql
SELECT c.FirstName, c.LastName, SUM(i.Total) AS TotalSpend
FROM Customer c JOIN Invoice i ON c.CustomerId = i.CustomerId
GROUP BY c.CustomerId ORDER BY TotalSpend DESC LIMIT 5
```

and the results are shown as a table and a bar chart.

## How it works

1. **Schema from the database.** At startup the app reads every table, column and foreign key from the database with `PRAGMA table_info` and `PRAGMA foreign_key_list`, so the model always sees the real schema instead of a hand-written copy.
2. **SQL generation.** The question and schema go to `gpt-4o-mini` at temperature 0. Any Markdown fences the model adds are stripped before the query runs.
3. **Safe execution.** The query runs on a read-only connection (see below), and the results are returned as JSON.
4. **Visualization.** The frontend renders a table and, when the result has a text column and a numeric column, a Chart.js bar chart.

## Security: read-only at the database level

The first version blocked queries containing words like `DROP` or `DELETE`. That approach failed in both directions:

- It **blocked safe questions**: "Show tracks with 'Drop' in the name" produced `LIKE '%Drop%'` and was rejected.
- It **missed risky commands** that weren't on the list, such as `CREATE`, `ATTACH` and `PRAGMA`.

The current version enforces read-only access in layers:

- The database is opened with SQLite's `mode=ro` URI flag and `PRAGMA query_only = ON`, so **SQLite itself refuses any write**, however the query is phrased (including a `DELETE` hidden inside a `WITH` clause).
- Only queries that start with `SELECT` or `WITH` are accepted.
- Only one statement can run per request, and results are capped at 1,000 rows.

These rules are covered by tests in `tests/test_nl2sql.py`.

## Evaluation

`eval/questions.json` contains 30 questions (10 easy, 10 medium, 10 hard), each with a hand-written gold SQL query. `eval/run_eval.py` sends each question through the app's pipeline, runs the generated SQL, and checks whether it returns the same rows as the gold query (execution accuracy). Column names, column order and row order are ignored, and extra columns are allowed.

```bash
python eval/run_eval.py
```

Results are written to `eval/RESULTS.md` (summary) and `eval/results.csv` (every question, the generated SQL and the outcome).

| Run | Score |
|---|---|
| Baseline (`eval/RESULTS_baseline.md`) | 26/30 (87%) |
| After adding prompt rules (`eval/RESULTS.md`) | 29/30 (97%) |
| Held-out set, never used for tuning (`eval/RESULTS_heldout.md`) | 9/10 (90%) |

**Note on the 29/30:** the prompt rules (group by primary key and show names; compute item-level revenue from `InvoiceLine`) were written after analyzing the baseline failures on these same 30 questions, so that score is not an unbiased estimate. To measure that fairly, `eval/heldout.json` has 10 more questions that were written separately, before the model was run on them, and were never used for tuning:

```bash
python eval/run_eval.py heldout
```

Its results are written to `eval/RESULTS_heldout.md`.

## Experiment: one-shot vs. agent

`agent.py` is a second version where the model works step by step with tools (`list_tables`, `describe_table`, `sample_values`, `run_query`, `submit_sql`) instead of writing the SQL in one call. Every query still goes through the same read-only guardrail.

| Version | Main set | Held-out | Total |
|---|---|---|---|
| One-shot (full schema in the prompt) | 29/30 | 9/10 | 38/40 |
| Agent (tools, schema on demand) | 28/30 | 10/10 | 38/40 |

**Finding:** on this 11-table database the agent did not improve accuracy and made several times more API calls per question. It fixed one held-out failure (#108) but introduced a new one (#24), where it joined `Employee.EmployeeId` to `Invoice.CustomerId`, probably because it looked up the schema selectively and missed the `Customer.SupportRepId` foreign key, which the one-shot version always sees. With a schema this small, putting it all in the prompt works as well as letting the model explore. A one-question difference is within run-to-run noise. Run it with `python eval/run_eval.py --agent` (add `heldout` for the held-out set).

## Run it locally

Requires Python 3.10+ and an OpenAI API key.

```bash
git clone https://github.com/muhammadn63/TalkToData.git
cd TalkToData
python3 -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
echo "OPENAI_API_KEY=your-key-here" > .env
python app.py
```

Then open http://127.0.0.1:5001. To turn on Flask's debug mode while developing, run `FLASK_DEBUG=1 python app.py`.

Run the offline tests (no API key needed):

```bash
python -m pytest
```

## Project structure

```
app.py              Flask routes
nl2sql.py           Schema reading, SQL generation, cleaning, validation, read-only execution
eval/
  questions.json    30 questions with gold SQL
  heldout.json      10 held-out questions, never used for tuning
  run_eval.py       Execution-accuracy evaluation
tests/
  test_nl2sql.py    Guardrail, schema and scoring tests
templates/          HTML page
static/             JavaScript (table + Chart.js) and CSS
chinook.db          Chinook sample database (music store: artists, albums, tracks, customers, invoices)
```

## Tech stack

Python, Flask, OpenAI API (`gpt-4o-mini`), SQLite, JavaScript, Chart.js
