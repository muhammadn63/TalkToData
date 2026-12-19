"""Load an NYC 311 CSV export into a SQLite database for TalkToData.

Usage:
    python load_311.py "~/Downloads/August 311.csv"            # writes nyc311.db
    python load_311.py "~/Downloads/August 311.csv" other.db   # custom output file

Then run the app or the eval on it:
    TALKTODATA_DB=nyc311.db python app.py
    python eval/run_eval.py nyc311

The CSV comes from NYC Open Data ("311 Service Requests from 2010 to Present",
exported for one month). Column names change slightly between exports (e.g.
"Complaint Type" became "Problem (formerly Complaint Type)"), so both are accepted.

Design choices:
- One table, service_requests, keeping the columns people ask about and
  dropping ones that are mostly empty (taxi, bridge, park fields).
- Dates are stored as 'YYYY-MM-DD HH:MM:SS' so SQLite's date() and strftime() work.
- hours_to_close is computed once at load time. It is NULL when a request has no
  closed date, or when the closed date is before the created date (a known data
  quality problem in 311 data), so it never contains negative durations.
- Text values are kept as they appear in the data (e.g. borough 'BROOKLYN',
  'Unspecified'), so the model has to deal with real-world values.
"""
import csv
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

DATE_FORMAT = "%m/%d/%Y %I:%M:%S %p"   # e.g. 08/31/2026 11:59:50 PM

# (database column, SQL type, accepted CSV headers)
COLUMNS = [
    ("unique_key", "INTEGER PRIMARY KEY", ["Unique Key"]),
    ("created_date", "TEXT", ["Created Date"]),
    ("closed_date", "TEXT", ["Closed Date"]),
    ("agency", "TEXT", ["Agency"]),
    ("agency_name", "TEXT", ["Agency Name"]),
    ("complaint_type", "TEXT", ["Problem (formerly Complaint Type)", "Complaint Type"]),
    ("descriptor", "TEXT", ["Problem Detail (formerly Descriptor)", "Descriptor"]),
    ("additional_details", "TEXT", ["Additional Details"]),
    ("location_type", "TEXT", ["Location Type"]),
    ("incident_zip", "TEXT", ["Incident Zip"]),
    ("incident_address", "TEXT", ["Incident Address"]),
    ("city", "TEXT", ["City"]),
    ("borough", "TEXT", ["Borough"]),
    ("community_board", "TEXT", ["Community Board"]),
    ("council_district", "TEXT", ["Council District"]),
    ("police_precinct", "TEXT", ["Police Precinct"]),
    ("status", "TEXT", ["Status"]),
    ("resolution_description", "TEXT", ["Resolution Description"]),
    ("open_data_channel_type", "TEXT", ["Open Data Channel Type"]),
    ("latitude", "REAL", ["Latitude"]),
    ("longitude", "REAL", ["Longitude"]),
]
DATE_COLUMNS = {"created_date", "closed_date"}
REAL_COLUMNS = {"latitude", "longitude"}
INDEXED = ["created_date", "borough", "agency", "complaint_type", "incident_zip"]


def parse_date(text):
    text = (text or "").strip()
    if not text:
        return None
    return datetime.strptime(text, DATE_FORMAT)


def find_headers(header_row):
    """Map each database column to its position in the CSV."""
    positions = {}
    for column, _, candidates in COLUMNS:
        for name in candidates:
            if name in header_row:
                positions[column] = header_row.index(name)
                break
        else:
            raise SystemExit(f"Could not find a CSV column for '{column}' "
                             f"(looked for: {candidates}).")
    return positions


def convert_row(raw, positions, stats):
    """Turn one CSV row into a tuple for the database, or None to skip it."""
    out = {}
    for column, _, _ in COLUMNS:
        value = raw[positions[column]].strip() if positions[column] < len(raw) else ""
        out[column] = value or None

    try:
        out["unique_key"] = int(out["unique_key"])
    except (TypeError, ValueError):
        stats["skipped_bad_key"] += 1
        return None

    try:
        created = parse_date(out["created_date"])
        closed = parse_date(out["closed_date"])
    except ValueError:
        stats["skipped_bad_date"] += 1
        return None
    if created is None:
        stats["skipped_bad_date"] += 1
        return None
    out["created_date"] = created.strftime("%Y-%m-%d %H:%M:%S")
    out["closed_date"] = closed.strftime("%Y-%m-%d %H:%M:%S") if closed else None

    hours = None
    if closed is None:
        stats["not_closed"] += 1
    elif closed < created:
        stats["closed_before_created"] += 1
    else:
        hours = round((closed - created).total_seconds() / 3600, 4)

    for column in REAL_COLUMNS:
        try:
            out[column] = float(out[column]) if out[column] else None
        except ValueError:
            out[column] = None

    return tuple(out[c] for c, _, _ in COLUMNS) + (hours,)


def load(csv_path, db_path):
    csv_path = Path(csv_path).expanduser()
    db_path = Path(db_path)
    if db_path.exists():
        db_path.unlink()   # rebuild from scratch so a rerun never duplicates rows

    conn = sqlite3.connect(db_path)
    column_sql = ",\n    ".join(f"{c} {t}" for c, t, _ in COLUMNS)
    conn.execute(f"CREATE TABLE service_requests (\n    {column_sql},\n    hours_to_close REAL\n)")

    stats = {"read": 0, "loaded": 0, "duplicate_keys": 0, "skipped_bad_key": 0,
             "skipped_bad_date": 0, "not_closed": 0, "closed_before_created": 0}
    placeholders = ", ".join("?" * (len(COLUMNS) + 1))
    insert = f"INSERT OR IGNORE INTO service_requests VALUES ({placeholders})"

    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        positions = find_headers(next(reader))
        batch = []
        for raw in reader:
            stats["read"] += 1
            row = convert_row(raw, positions, stats)
            if row is not None:
                batch.append(row)
            if len(batch) >= 10_000:
                before = conn.total_changes
                conn.executemany(insert, batch)
                stats["loaded"] += conn.total_changes - before
                batch.clear()
        if batch:
            before = conn.total_changes
            conn.executemany(insert, batch)
            stats["loaded"] += conn.total_changes - before

    good_rows = stats["read"] - stats["skipped_bad_key"] - stats["skipped_bad_date"]
    stats["duplicate_keys"] = good_rows - stats["loaded"]

    for column in INDEXED:
        conn.execute(f"CREATE INDEX idx_{column} ON service_requests({column})")
    conn.commit()
    first, last = conn.execute(
        "SELECT MIN(created_date), MAX(created_date) FROM service_requests").fetchone()
    conn.close()

    print(f"Loaded {stats['loaded']:,} requests into {db_path} "
          f"(created {first} to {last}).")
    print(f"  CSV rows read:                {stats['read']:,}")
    print(f"  Skipped (bad key or date):    {stats['skipped_bad_key'] + stats['skipped_bad_date']:,}")
    print(f"  Duplicate keys ignored:       {stats['duplicate_keys']:,}")
    print(f"  Not closed (no closed date):  {stats['not_closed']:,}")
    print(f"  Closed before created:        {stats['closed_before_created']:,} "
          f"(hours_to_close left empty)")
    return stats


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    load(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "nyc311.db")
