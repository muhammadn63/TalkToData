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
