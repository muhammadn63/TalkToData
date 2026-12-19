"""Offline tests (no API key needed). Run with: python -m pytest"""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nl2sql import UnsafeQueryError, clean_sql, get_db_schema, run_query  # noqa: E402

sys.path.insert(0, str(ROOT / "eval"))
from run_eval import results_match  # noqa: E402


# --- Guardrail: safe questions that a keyword blacklist used to block ---

@pytest.mark.parametrize("sql", [
    "SELECT Name FROM Track WHERE Name LIKE '%Drop%'",
    "SELECT * FROM Invoice WHERE BillingAddress LIKE '%Update%'",
    "WITH t AS (SELECT * FROM Track) SELECT COUNT(*) FROM t",
    "-- comment first\nSELECT 1",
])
def test_safe_queries_run(sql):
    run_query(sql)


# --- Guardrail: anything that writes or touches other files is refused ---

@pytest.mark.parametrize("sql", [
    "DROP TABLE Track",
    "DELETE FROM Customer",
    "UPDATE Track SET UnitPrice = 0",
    "INSERT INTO Genre (Name) VALUES ('x')",
    "CREATE TABLE hack (id INTEGER)",
    "ATTACH DATABASE 'other.db' AS other",
    "PRAGMA writable_schema = ON",
])
def test_non_select_blocked(sql):
    with pytest.raises(UnsafeQueryError):
        run_query(sql)


def test_write_hidden_in_cte_is_refused_by_database():
    # Starts with WITH, so it passes the prefix check, but the read-only
    # connection refuses the write.
    with pytest.raises(sqlite3.OperationalError):
        run_query("WITH x AS (SELECT 1) DELETE FROM Genre")


def test_multiple_statements_refused():
    with pytest.raises(Exception):
        run_query("SELECT 1; DROP TABLE Track")


def test_database_unchanged():
    _, rows = run_query("SELECT COUNT(*) AS n FROM Genre")
    assert rows[0]["n"] == 25


# --- Markdown fences ---

@pytest.mark.parametrize("raw", [
    "```sql\nSELECT 1;\n```",
    "```\nSELECT 1\n```",
    "Here is the query:\n```sql\nSELECT 1\n```",
    "  SELECT 1;  ",
])
def test_clean_sql_strips_fences(raw):
    assert clean_sql(raw) == "SELECT 1"


# --- Schema is read from the real database ---

def test_schema_has_all_tables_and_columns():
    schema = get_db_schema()
    for table in ["Album", "Artist", "Customer", "Employee", "Genre", "Invoice",
                  "InvoiceLine", "MediaType", "Playlist", "PlaylistTrack", "Track"]:
        assert f"{table}(" in schema
    assert "Email" in schema and "City" in schema
    assert "SupportRepId -> Employee.EmployeeId" in schema


# --- Eval set and scoring ---

def test_all_gold_queries_run():
    questions = json.loads((ROOT / "eval" / "questions.json").read_text())
    assert len(questions) == 30
    heldout = json.loads((ROOT / "eval" / "heldout.json").read_text())
    assert len(heldout) == 10
    for q in questions + heldout:
        run_query(q["gold_sql"])


def test_results_match_ignores_order_names_and_extra_columns():
    gold = [{"Name": "Rock", "n": 1297}, {"Name": "Jazz", "n": 130}]
    pred = [{"genre": "Jazz", "count": 130, "GenreId": 2},
            {"genre": "Rock", "count": 1297, "GenreId": 1}]
    assert results_match(gold, pred)
    assert not results_match(gold, pred[:1])
    assert not results_match(gold, [{"g": "Rock", "c": 1}, {"g": "Jazz", "c": 130}])


# --- Agent tools (offline, no API key needed) ---

import agent  # noqa: E402


def test_agent_list_tables():
    tables = agent.tool_list_tables()["tables"]
    assert "Invoice" in tables and "Track" in tables


def test_agent_describe_table_has_keys():
    info = agent.tool_describe_table("Invoice")
    names = [c["name"] for c in info["columns"]]
    assert "InvoiceId" in names and "Total" in names
    assert any("Customer" in fk for fk in info["foreign_keys"])


def test_agent_sample_values():
    values = agent.tool_sample_values("Customer", "Country")["values"]
    assert 0 < len(values) <= 10


def test_agent_rejects_unknown_table_and_column():
    assert "error" in json.loads(agent.call_tool("describe_table", {"table": "Nope"}))
    assert "error" in json.loads(
        agent.call_tool("sample_values", {"table": "Customer", "column": "Nope"}))


def test_agent_run_query_previews_rows():
    out = agent.tool_run_query("SELECT TrackId FROM Track")
    assert out["row_count"] > 10 and len(out["first_rows"]) == 10


def test_agent_run_query_stays_read_only():
    out = json.loads(agent.call_tool("run_query", {"sql": "DELETE FROM Track"}))
    assert "error" in out


def test_agent_loop_with_fake_model(monkeypatch):
    """Fake model: tests a query, then submits it. Checks the loop wiring without an API key."""
    from types import SimpleNamespace as NS

    script = [
        [("run_query", {"sql": "SELECT COUNT(*) AS n FROM Customer"})],
        [("submit_sql", {"sql": "```sql\nSELECT COUNT(*) AS n FROM Customer;\n```"})],
    ]
    seen_messages = []

    def fake_create(**kwargs):
        seen_messages.append(list(kwargs["messages"]))
        calls = script.pop(0)
        tool_calls = [NS(id=f"call_{i}", function=NS(name=n, arguments=json.dumps(a)))
                      for i, (n, a) in enumerate(calls)]
        return NS(choices=[NS(message=NS(content=None, tool_calls=tool_calls))])

    fake_client = NS(chat=NS(completions=NS(create=fake_create)))
    monkeypatch.setattr(agent, "get_client", lambda: fake_client)

    sql, steps = agent.agent_generate_sql("How many customers are there?")
    assert sql == "SELECT COUNT(*) AS n FROM Customer"
    assert [s[0] for s in steps] == ["run_query", "submit_sql"]
    # The tool result was sent back to the model before its second turn
    assert seen_messages[1][-1]["role"] == "tool"


def test_schema_map_shows_join_paths():
    """The hybrid map must include the Customer -> Employee link the agent missed in #24."""
    m = agent.schema_map()
    assert "SupportRepId -> Employee.EmployeeId" in m
    assert "Invoice" in m and "Track" in m


def _fake_client(script, seen_kwargs=None):
    """Fake OpenAI client. Each script item is either a list of (tool, args)
    tool calls, or a string for a plain-text reply with no tool call."""
    from types import SimpleNamespace as NS

    def fake_create(**kwargs):
        if seen_kwargs is not None:
            seen_kwargs.append(kwargs)
        item = script.pop(0)
        if isinstance(item, str):
            return NS(choices=[NS(message=NS(content=item, tool_calls=None))])
        tool_calls = [NS(id=f"call_{i}", function=NS(name=n, arguments=json.dumps(a)))
                      for i, (n, a) in enumerate(item)]
        return NS(choices=[NS(message=NS(content=None, tool_calls=tool_calls))])

    return NS(chat=NS(completions=NS(create=fake_create)))


def test_agent_forces_tool_use(monkeypatch):
    seen = []
    client = _fake_client([[("submit_sql", {"sql": "SELECT 1"})]], seen)
    monkeypatch.setattr(agent, "get_client", lambda: client)
    agent.agent_generate_sql("anything")
    assert seen[0]["tool_choice"] == "required"


def test_agent_text_reply_falls_back_to_last_good_query(monkeypatch):
    """Bug from the first hybrid run: the model answered in prose ("There are 347
    albums") and that sentence was treated as SQL. Now the last query that ran
    successfully is used, and the prose is never returned."""
    client = _fake_client([
        [("run_query", {"sql": "SELECT COUNT(*) FROM Album"})],
        [("run_query", {"sql": "SELECT nope FROM Album"})],   # fails, must not be kept
        "There are 347 albums in the database.",
    ])
    monkeypatch.setattr(agent, "get_client", lambda: client)
    sql, _ = agent.agent_generate_sql("How many albums are in the database?")
    assert sql == "SELECT COUNT(*) FROM Album"


def test_agent_text_reply_without_any_query_returns_empty(monkeypatch):
    client = _fake_client(["There are 347 albums."])
    monkeypatch.setattr(agent, "get_client", lambda: client)
    sql, _ = agent.agent_generate_sql("How many albums are in the database?")
    assert sql == ""


# --- NYC 311 loader and grading (offline) ---



import load_311  # noqa: E402

FIXTURE_311 = Path(__file__).parent / "fixtures" / "sample_311.csv"


def test_load_311_cleans_rows(tmp_path):
    db = tmp_path / "nyc311.db"
    stats = load_311.load(FIXTURE_311, db)
    assert stats["read"] == 6
    assert stats["loaded"] == 4            # bad key skipped, duplicate key ignored
    assert stats["duplicate_keys"] == 1
    assert stats["closed_before_created"] == 1

    conn = sqlite3.connect(db)
    rows = dict(conn.execute("SELECT unique_key, hours_to_close FROM service_requests"))
    assert rows[1] == 2.0                  # 9:15 AM -> 11:15 AM
    assert rows[2] is None                 # not closed
    assert rows[3] is None                 # closed before created: left empty, never negative
    assert rows[4] == 192.0                # 8 days
    created = conn.execute(
        "SELECT created_date, complaint_type, borough FROM service_requests WHERE unique_key = 2"
    ).fetchone()
    assert created == ("2026-08-01 23:30:00", "Illegal Parking", "QUEENS")
    conn.close()


def test_load_311_rerun_does_not_duplicate(tmp_path):
    db = tmp_path / "nyc311.db"
    load_311.load(FIXTURE_311, db)
    stats = load_311.load(FIXTURE_311, db)
    assert stats["loaded"] == 4


def test_nyc311_gold_queries_run(tmp_path, monkeypatch):
    """Every NYC 311 gold query must be valid SQL against the loaded schema."""
    db = tmp_path / "nyc311.db"
    load_311.load(FIXTURE_311, db)
    questions = json.loads((ROOT / "eval" / "nyc311.json").read_text())
    assert len(questions) == 15
    for q in questions:
        run_query(q["gold_sql"], db)


def test_scoring_treats_numeric_text_as_numbers():
    assert results_match([{"hour": "09", "n": 5}], [{"h": 9, "count": 5}])
    assert not results_match([{"hour": "09"}], [{"h": 10}])


# --- NYC crashes loader (offline) ---

import load_crashes  # noqa: E402

FIXTURE_CRASHES = Path(__file__).parent / "fixtures" / "sample_crashes.csv"


def test_load_crashes_cleans_rows(tmp_path):
    db = tmp_path / "nyc_crashes.db"
    stats = load_crashes.load(FIXTURE_CRASHES, db)
    assert stats["read"] == 6
    assert stats["loaded"] == 3            # no-id and bad-date rows skipped, duplicate ignored
    assert stats["duplicate_keys"] == 1
    assert stats["skipped_bad_row"] == 2
    assert stats["vehicles"] == 5          # 2 + 1 + 2

    conn = sqlite3.connect(db)
    crash = conn.execute(
        "SELECT crash_date, crash_time, borough, zip_code, latitude, longitude, persons_killed "
        "FROM crashes WHERE collision_id = 'b2'").fetchone()
    # date reformatted, time zero-padded, blank borough/ZIP -> NULL, (0, 0) location -> NULL
    assert crash == ("2025-01-05", "09:05", None, None, None, None, 1)
    street = conn.execute(
        "SELECT on_street FROM crashes WHERE collision_id = 'a1'").fetchone()[0]
    assert street == "ROCKAWAY PKWY"       # trailing spaces removed
    vehicles = conn.execute(
        "SELECT vehicle_number, vehicle_type, contributing_factor FROM vehicles "
        "WHERE collision_id = 'b2'").fetchall()
    assert vehicles == [(1, "Sedan", "Unsafe Speed")]
    conn.close()


def test_crashes_gold_queries_run(tmp_path):
    db = tmp_path / "nyc_crashes.db"
    load_crashes.load(FIXTURE_CRASHES, db)
    questions = json.loads((ROOT / "eval" / "crashes.json").read_text())
    assert len(questions) == 15
    for q in questions:
        for sql in [q["gold_sql"], *q.get("alt_gold_sql", [])]:
            run_query(sql, db)


# --- Web app (offline: the agent is replaced by a fake) ---

import app as webapp  # noqa: E402


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(webapp, "agent_generate_sql",
                        lambda q, hybrid, db_path: ("SELECT COUNT(*) AS n FROM Album",
                                                    [("run_query", {}), ("submit_sql", {})]))
    webapp._visitor_times.clear()
    webapp._day["count"] = 0
    return webapp.app.test_client()


def test_app_answers_on_chosen_database(client):
    r = client.post("/generate-and-run", json={"question": "How many albums?", "database": "chinook"})
    body = r.get_json()
    assert r.status_code == 200
    assert body["data"] == [{"n": 347}]
    assert body["steps"] == ["run_query", "submit_sql"]


def test_app_rejects_bad_input(client):
    assert client.post("/generate-and-run", json={"question": ""}).status_code == 400
    assert client.post("/generate-and-run", json={"question": "x" * 301}).status_code == 400
    assert client.post("/generate-and-run",
                       json={"question": "hi", "database": "../secret"}).status_code == 400


def test_app_limits_questions_per_visitor(client, monkeypatch):
    monkeypatch.setattr(webapp, "PER_VISITOR_PER_HOUR", 2)
    for _ in range(2):
        assert client.post("/generate-and-run", json={"question": "q", "database": "chinook"}).status_code == 200
    assert client.post("/generate-and-run", json={"question": "q", "database": "chinook"}).status_code == 429


def test_index_lists_databases(client):
    page = client.get("/").get_data(as_text=True)
    assert "Chinook music store" in page
