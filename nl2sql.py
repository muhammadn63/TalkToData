"""Core NL2SQL logic, shared by the Flask app and the evaluation script."""
import os
import re
import sqlite3
from pathlib import Path

from openai import OpenAI

BASE_DIR = Path(__file__).resolve().parent


def _db_path():
    """Which database to use: set TALKTODATA_DB (e.g. nyc311.db), default Chinook."""
    path = Path(os.environ.get("TALKTODATA_DB", "chinook.db"))
    return path if path.is_absolute() else BASE_DIR / path


DB_PATH = _db_path()
MODEL = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
MAX_ROWS = 1000

_client = None
_schema_cache = None


class UnsafeQueryError(Exception):
    """Raised when generated SQL is not a single read-only query."""


def get_client():
    global _client
    if _client is None:
        _client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
    return _client


def connect_readonly(db_path=DB_PATH):
    """Open the database read-only. SQLite itself refuses any write."""
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.execute("PRAGMA query_only = ON")
    return conn


def get_db_schema(db_path=DB_PATH):
    """Read every table, column and foreign key from the real database."""
    global _schema_cache
    if _schema_cache is not None and db_path == DB_PATH:
        return _schema_cache

    conn = connect_readonly(db_path)
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )]
        lines = []
        for table in tables:
            cols = []
            for _, name, col_type, _, _, pk in conn.execute(f'PRAGMA table_info("{table}")'):
                col = f"{name} {col_type}".strip()
                if pk:
                    col += " PK"
                cols.append(col)
            fks = [
                f"{fk[3]} -> {fk[2]}.{fk[4]}"
                for fk in conn.execute(f'PRAGMA foreign_key_list("{table}")')
            ]
            line = f"{table}({', '.join(cols)})"
            if fks:
                line += f"  FK: {'; '.join(fks)}"
            lines.append(line)
    finally:
        conn.close()

    schema = "\n".join(lines)
    if db_path == DB_PATH:
        _schema_cache = schema
    return schema


# Short notes about what columns mean, per database (like a data dictionary).
# They explain meaning and formats, not specific values, so the model still has
# to find out how values are actually spelled.
DB_NOTES = {
    "chinook": (
        "- Revenue for tracks, albums, artists or genres is "
        "SUM(InvoiceLine.UnitPrice * InvoiceLine.Quantity); "
        "Invoice.Total is the total of a whole invoice."
    ),
    "nyc311": (
        "- Each row in service_requests is one NYC 311 service request.\n"
        "- created_date and closed_date are text in 'YYYY-MM-DD HH:MM:SS' format; "
        "use date() and strftime() to work with them.\n"
        "- hours_to_close is the time from created_date to closed_date in hours. It is "
        "NULL when the request has no closed date or the dates are inconsistent.\n"
        "- complaint_type is the main category of the request; descriptor is the detail."
    ),
    "nyc_crashes": (
        "- Each row in crashes is one police-reported NYC motor vehicle crash.\n"
        "- crash_date is text in 'YYYY-MM-DD' format and crash_time is text in 'HH:MM' "
        "(24-hour) format; use date(), time() and strftime() to work with them.\n"
        "- The persons_* columns are totals; pedestrians, cyclists and motorists are "
        "the breakdown of who was injured or killed.\n"
        "- vehicles has one row per vehicle in a crash (vehicle_number 1 to 5), with "
        "that vehicle's type and contributing factor. borough and zip_code are NULL "
        "when not recorded."
    ),
}


def db_notes(db_path=DB_PATH):
    return DB_NOTES.get(Path(db_path).stem, "")


def clean_sql(text):
    """Strip ```sql fences and surrounding prose/whitespace the model may add."""
    text = text.strip()
    fenced = re.search(r"```(?:sql|sqlite)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1)
    return text.strip().rstrip(";").strip()


def validate_sql(sql):
    """Allow exactly one statement that starts with SELECT or WITH."""
    if not sql:
        raise UnsafeQueryError("The model returned an empty query.")
    # Ignore leading SQL comments when checking the first keyword
    body = re.sub(r"^(\s*(--[^\n]*\n|/\*.*?\*/))*", "", sql, flags=re.DOTALL).lstrip()
    first_word = body.split(None, 1)[0].upper() if body else ""
    if first_word not in ("SELECT", "WITH"):
        raise UnsafeQueryError(
            f"Only read-only SELECT queries are allowed (got '{first_word or 'nothing'}')."
        )
    # Python's sqlite3 refuses to run more than one statement per execute(),
    # so "SELECT 1; DROP TABLE x" fails before anything runs.


def generate_sql(question, db_path=DB_PATH):
    system_prompt = (
        "You translate questions into SQLite queries for this database.\n"
        f"Schema:\n{get_db_schema(db_path)}\n\n"
        "Rules: return ONE read-only SELECT query and nothing else. "
        "No markdown, no explanation. Use only the tables and columns listed.\n"
        "- When grouping by an entity, GROUP BY its primary key and also SELECT its "
        "readable name (e.g. Playlist.Name, an employee's FirstName and LastName). "
        "Names are not unique, so never group by name alone.\n"
        "- When grouping by a plain value column (a category, a city, a borough), GROUP BY that column only, never by the primary key of the rows being counted."
    )
    notes = db_notes(db_path)
    if notes:
        system_prompt += "\n" + notes
    response = get_client().chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": question},
        ],
        temperature=0,
    )
    return clean_sql(response.choices[0].message.content)


def run_query(sql, db_path=DB_PATH):
    """Validate, then run on a read-only connection. Returns (columns, rows as dicts)."""
    validate_sql(sql)
    conn = connect_readonly(db_path)
    try:
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(sql)
        columns = [d[0] for d in cursor.description] if cursor.description else []
        rows = [dict(r) for r in cursor.fetchmany(MAX_ROWS)]
    finally:
        conn.close()
    return columns, rows
