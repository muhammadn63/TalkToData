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

## Experiment: one-shot vs. agent vs. hybrid

Three ways of turning a question into SQL, all sharing the same read-only guardrail:

- **One-shot** (`nl2sql.py`): the full schema goes in the prompt and the model writes the SQL in one call.
- **Agent** (`agent.py`): the model starts with no schema and works step by step with tools: `list_tables`, `describe_table`, `sample_values`, `run_query` (test a query and see the result or error) and `submit_sql`.
- **Hybrid** (`agent.py`, `hybrid=True`): the agent also gets a short map of every table and its foreign-key links, and uses the tools for column details and testing.

Each version answered both question sets 3 times (`--runs 3`):

| Version | Main set (3 runs) | Held-out (3 runs) | Total | Tool calls per question |
|---|---|---|---|---|
| One-shot | 29, 29, 29 | 9, 9, 9 | 38/40 | — (1 API call) |
| Agent | 28, 28, 28 | 10, 10, 10 | 38/40 | 4.9 |
| **Hybrid** | **29, 29, 29** | **10, 10, 10** | **39/40** | **3.9** |

**Findings**

- **Scores were identical across all 3 runs for every version** (temperature 0), so the results are repeatable. With 40 questions, a one-question gap is small, so the main evidence is the specific failures each version fixed or caused.
- **Testing queries helps.** One-shot always fails held-out #108 ("which customer has the largest single invoice?"): it lists every customer's largest invoice instead of picking one. Both tool-using versions run their query, see the result and fix it.
- **Exploring without a map hurts.** The plain agent always fails #24 ("which sales agent generated the most sales?"), joining `Employee.EmployeeId` to `Invoice.CustomerId`. It looks up tables selectively and misses the `Customer.SupportRepId` link to `Employee`.
- **The hybrid gets both benefits.** The map prevents the wrong join and the tools catch the wrong result shape. It is the most accurate version, and needs fewer tool calls than the plain agent (3.9 vs. 4.9) because it doesn't have to explore.
- **The remaining miss (#20) is shared by all three:** they list all 8 employees with a `LEFT JOIN`, including managers with 0 customers, instead of only the 3 sales support agents.
- **Cost:** the hybrid makes about 4–5 model calls per question vs. 1 for one-shot.

**Bug found along the way:** in the first hybrid run the model sometimes answered in plain English ("There are 347 albums") instead of calling `submit_sql`, and the agent passed that sentence on as SQL. The fix was to force a tool call every turn (`tool_choice="required"`) and, as a safety net, never treat text as SQL: the agent falls back to the last query that ran without an error. Both are covered by tests.

Run it with `python eval/run_eval.py --hybrid` (or `--agent`); add `heldout` for the held-out set and `--runs 3` to repeat.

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
agent.py            Agent and hybrid versions: tools, table map, agent loop
eval/
  questions.json    30 questions with gold SQL
  heldout.json      10 held-out questions, never used for tuning
  run_eval.py       Execution-accuracy evaluation (one-shot, agent or hybrid; repeated runs)
tests/
  test_nl2sql.py    Guardrail, schema, scoring and agent tests (32, no API key needed)
templates/          HTML page
static/             JavaScript (table + Chart.js) and CSS
chinook.db          Chinook sample database (music store: artists, albums, tracks, customers, invoices)
```

## Tech stack

Python, Flask, OpenAI API (`gpt-4o-mini`), SQLite, JavaScript, Chart.js
