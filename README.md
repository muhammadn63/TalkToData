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

The web app uses the **hybrid agent** (the most accurate version in the experiment below): it gets a map of the tables, looks up columns and real values with tools, tests its query, and then submits it. The original one-shot pipeline works like this:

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

Each version answered every question set 3 times (`--runs 3`), on three different databases:

| Version | Chinook main (30) | Chinook held-out (10) | NYC 311 (15) | NYC crashes (15) | Total (70) | Tool calls per question |
|---|---|---|---|---|---|---|
| One-shot | 29, 29, 29 | 9, 9, 9 | 13, 13, 13 | 10, 10, 10 | 61.0 (87%) | — (1 API call) |
| Agent | 28, 29, 29 | 10, 10, 10 | 14, 15, 14 | 14, 14, 14 | **67.0 (96%)** | 4.9 |
| Hybrid | 29, 29, 29 | 10, 10, 10 | 14, 13, 15 | 14, 14, 14 | **67.0 (96%)** | 4.2 |

Totals are averages over the 3 runs.

**Findings**

- **Tools are what help.** Both tool-using versions beat one-shot on every database, and the gap grows with messier data: 1 question on Chinook, about 1 on NYC 311, and 4 on NYC crashes. Agent and hybrid tie overall (67.0 each); the small differences between them are within run-to-run variation.
- **The table map saves work on clean schemas, not accuracy.** On Chinook and 311 the hybrid needed about 4.0 tool calls per question vs. 4.8 for the plain agent. On the crash data the two used about the same (5.0 vs. 4.9).
- **One-shot fails on real-world values it cannot see.** On the crash data it wrote `borough = 'Queens'` (the data says `QUEENS`), listed NULL as a "vehicle type" and as the top ZIP code, and on 311 it guessed `complaint_type = 'Noise'` (real values are `Noise - Residential` and so on). The tool-using versions look at the data or test their query first and avoid these.
- **Testing queries catches wrong result shapes.** One-shot always fails Chinook held-out #108 ("which customer has the largest single invoice?"): it lists every customer's largest invoice instead of picking one. Both tool-using versions run their query, see the result and fix it.
- **Tool-using versions still sometimes guess.** They miss NYC 311 #314 in some runs by writing `'Noise'` without checking. No hint was added to the prompt for this, so the test is not tuned to the answers.
- **A miss shared by all three (crashes #414, "how many crashes involved more than one vehicle?"):** they group by crash and count inside each group, returning thousands of rows of `1` instead of one total. The agents run this query and see the result but do not notice it is the wrong shape.
- **Agents are less repeatable.** One-shot gave the same score on every run (temperature 0). The agents sometimes took different paths and got different scores (e.g. 14, 13, 15), which is why every version is run 3 times.
- **The shared miss on Chinook (#20):** all three list all 8 employees with a `LEFT JOIN`, including managers with 0 customers, instead of only the 3 sales support agents.
- **Cost:** the tool-using versions make about 4–5 model calls per question vs. 1 for one-shot.

**Bugs found along the way**

- **Prose instead of SQL:** in the first hybrid run the model sometimes answered in plain English ("There are 347 albums") instead of calling `submit_sql`, and the agent passed that sentence on as SQL. Fix: force a tool call every turn (`tool_choice="required"`) and never treat text as SQL; fall back to the last query that ran without an error.
- **A rule that only fit one database:** the prompt rule "group by the entity's primary key" was written so Chinook customers with the same name are not merged. On NYC 311 the model applied it to the request ID (`GROUP BY unique_key, borough`), which made every request its own group. One-shot scored 8/15 until the rule was made general: group by a plain column (borough, complaint type) on its own. After the fix it scored 13/15, and Chinook scores did not drop.
- **Running out of steps:** the agent once used all 8 allowed tool calls without submitting, so it returned an empty query. Now it must call `submit_sql` on its last allowed step.

**Grading note:** a few NYC 311 questions accept two correct answers (`alt_gold_sql` in `eval/nyc311.json`): borough breakdowns with or without the `Unspecified` row, and agencies listed by code (`NYPD`) or full name. Both versions are written out, so grading is still exact.

Run it with `python eval/run_eval.py --hybrid` (or `--agent`); add `heldout` or `nyc311` for the other question sets and `--runs 3` to repeat.

## Second dataset: NYC 311 service requests

To check that TalkToData is not tuned to one database, it also runs on NYC 311 data
(one row per service request: complaint type, agency, borough, zip code, created and
closed times). `load_311.py` streams the NYC Open Data CSV into SQLite, converts dates to
`YYYY-MM-DD HH:MM:SS`, skips bad rows, ignores duplicate keys, and adds `hours_to_close`
(left empty when a request is still open or the closed time is before the created time).

```bash
python load_311.py "path/to/311.csv"            # builds nyc311.db (not committed: too large)
python eval/run_eval.py nyc311 --gold           # print the gold answers, no API calls
python eval/run_eval.py nyc311                  # one-shot
python eval/run_eval.py nyc311 --hybrid         # hybrid agent
TALKTODATA_DB=nyc311.db python app.py           # web app on the 311 data
```

`eval/nyc311.json` has 15 questions (5 easy, 6 medium, 4 hard) with gold SQL, written before any model was run on them. The August 2026 file loads 328,400 requests. Results are in the experiment table above.

## Third dataset: NYC motor vehicle crashes

NYPD's police-reported crashes for 2025 (NYC Open Data, "Motor Vehicle Collisions -
Crashes"). `load_crashes.py` splits the wide CSV (up to 5 vehicles per row in separate
columns) into two tables, `crashes` (one row per crash: date, time, place, injuries,
deaths) and `vehicles` (one row per vehicle: type and contributing factor), so questions
about vehicles or factors need a join. It reformats dates and times, turns blank boroughs
and ZIP codes into NULL, and drops (0, 0) locations.

```bash
python load_crashes.py "path/to/crashes.csv"    # builds nyc_crashes.db (not committed)
python eval/run_eval.py crashes --gold          # print the gold answers, no API calls
python eval/run_eval.py crashes --hybrid --runs 3
```

`eval/crashes.json` has 15 questions (5 easy, 5 medium, 5 hard) with gold SQL, written
before any model was run on them. The 2025 file loads 85,559 crashes and 159,747 vehicles.
While checking the gold answers, two questions were corrected before any model run:
"Does Not Apply" is a placeholder like "Unspecified", not a cause, so both are excluded.
Results are in the experiment table above.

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

Then open http://127.0.0.1:5001. The database menu lists every database that exists locally (`chinook.db` always; `nyc311.db` and `nyc_crashes.db` after running their loaders). To turn on Flask's debug mode while developing, run `FLASK_DEBUG=1 python app.py`.

### Deploying the demo

The demo runs on [Render](https://render.com) from `render.yaml`. GitHub rejects files over 100 MB, so `make_demo_dbs.py` builds slimmer copies of the NYC databases in `demo_data/` (same rows, fewer text columns), and those are committed. Each question costs a few model calls, so the app limits each visitor to 15 questions an hour and the whole demo to 300 a day (`DEMO_PER_VISITOR_PER_HOUR`, `DEMO_PER_DAY_TOTAL`), and a monthly budget is set on the OpenAI account.

Run the offline tests (no API key needed):

```bash
python -m pytest
```

## Project structure

```
app.py              Flask routes, database menu, demo limits
load_311.py         NYC 311 CSV -> nyc311.db
load_crashes.py     NYC crashes CSV -> nyc_crashes.db (crashes + vehicles tables)
make_demo_dbs.py    Slim copies of the NYC databases for the online demo (demo_data/)
render.yaml         Render deployment settings
nl2sql.py           Schema reading, SQL generation, cleaning, validation, read-only execution
agent.py            Agent and hybrid versions: tools, table map, agent loop
eval/
  questions.json    30 questions with gold SQL
  heldout.json      10 held-out questions, never used for tuning
  nyc311.json       15 NYC 311 questions
  crashes.json      15 NYC crash questions
  run_eval.py       Execution-accuracy evaluation (one-shot, agent or hybrid; repeated runs)
tests/
  test_nl2sql.py    Guardrail, schema, scoring, loader, agent and web app tests (42, no API key needed)
templates/          HTML page
static/             JavaScript (table + Chart.js) and CSS
chinook.db          Chinook sample database (music store: artists, albums, tracks, customers, invoices)
```

## Tech stack

Python, Flask, OpenAI API (`gpt-4o-mini`), SQLite, JavaScript, Chart.js
