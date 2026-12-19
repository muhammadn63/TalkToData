"""Load an NYC Motor Vehicle Collisions (Crashes) CSV into SQLite for TalkToData.

Usage:
    python load_crashes.py ~/Desktop/CAPSTONE/NYC_Crashes_2025_Raw.csv            # writes nyc_crashes.db
    python load_crashes.py ~/Desktop/CAPSTONE/NYC_Crashes_2025_Raw.csv other.db   # custom output file

Then run the app or the eval on it:
    TALKTODATA_DB=nyc_crashes.db python app.py
    python eval/run_eval.py crashes

The CSV comes from NYC Open Data ("Motor Vehicle Collisions - Crashes", NYPD).
Each row is one police-reported crash, with up to 5 vehicles in wide columns
(CONTRIBUTING FACTOR VEHICLE 1..5, VEHICLE TYPE CODE 1..5).

Design choices:
- Two tables instead of one wide table:
    crashes   one row per crash (date, time, place, injury and death counts)
    vehicles  one row per vehicle in a crash (vehicle type, contributing factor)
  "Which factors are most common?" then becomes one GROUP BY over vehicles
  instead of combining five columns, and the model has to use a join.
- crash_date is stored as 'YYYY-MM-DD' and crash_time as 'HH:MM' (24-hour,
  zero-padded), so SQLite's date and time functions work.
- Blank borough and ZIP code become NULL. Latitude/longitude of 0 (no real
  location) become NULL.
- A vehicle slot is kept only if it has a vehicle type or a contributing factor.
- Text values are kept as they appear (e.g. 'Unspecified', 'Sedan' vs 'SEDAN'),
  so the model has to deal with real-world values.
"""
import csv
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

CRASH_COLUMNS = [
    # (database column, SQL type, CSV header)
    ("collision_id", "TEXT PRIMARY KEY", "COLLISION_ID"),
    ("crash_date", "TEXT", "CRASH DATE"),
    ("crash_time", "TEXT", "CRASH TIME"),
    ("borough", "TEXT", "BOROUGH"),
    ("zip_code", "TEXT", "ZIP CODE"),
    ("latitude", "REAL", "LATITUDE"),
    ("longitude", "REAL", "LONGITUDE"),
    ("on_street", "TEXT", "ON STREET NAME"),
    ("cross_street", "TEXT", "CROSS STREET NAME"),
    ("off_street", "TEXT", "OFF STREET NAME"),
    ("persons_injured", "INTEGER", "NUMBER OF PERSONS INJURED"),
    ("persons_killed", "INTEGER", "NUMBER OF PERSONS KILLED"),
    ("pedestrians_injured", "INTEGER", "NUMBER OF PEDESTRIANS INJURED"),
    ("pedestrians_killed", "INTEGER", "NUMBER OF PEDESTRIANS KILLED"),
    ("cyclists_injured", "INTEGER", "NUMBER OF CYCLIST INJURED"),
    ("cyclists_killed", "INTEGER", "NUMBER OF CYCLIST KILLED"),
    ("motorists_injured", "INTEGER", "NUMBER OF MOTORIST INJURED"),
    ("motorists_killed", "INTEGER", "NUMBER OF MOTORIST KILLED"),
]
INT_COLUMNS = {c for c, t, _ in CRASH_COLUMNS if t == "INTEGER"}
MAX_VEHICLES = 5


def parse_date(text):
    return datetime.strptime(text.strip(), "%m/%d/%Y").strftime("%Y-%m-%d")


def parse_time(text):
    hour, minute = text.strip().split(":")[:2]
    hour, minute = int(hour), int(minute)
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError(text)
    return f"{hour:02d}:{minute:02d}"


def find_headers(header_row):
    header_row = [h.strip() for h in header_row]
    needed = [h for _, _, h in CRASH_COLUMNS]
    for n in range(1, MAX_VEHICLES + 1):
        needed += [f"CONTRIBUTING FACTOR VEHICLE {n}", f"VEHICLE TYPE CODE {n}"]
    missing = [h for h in needed if h not in header_row]
    if missing:
        raise SystemExit(f"CSV is missing columns: {missing}")
    return {h: header_row.index(h) for h in needed}


def convert_row(raw, pos, stats):
    """Return (crash_tuple, [vehicle_tuples]) or None to skip the row."""
    def get(header):
        i = pos[header]
        value = raw[i].strip() if i < len(raw) else ""
        return value or None

    out = {column: get(header) for column, _, header in CRASH_COLUMNS}
    if not out["collision_id"]:
        stats["skipped_bad_row"] += 1
        return None
    try:
        out["crash_date"] = parse_date(out["crash_date"] or "")
        out["crash_time"] = parse_time(out["crash_time"] or "")
    except ValueError:
        stats["skipped_bad_row"] += 1
        return None

    for column in INT_COLUMNS:
        try:
            out[column] = int(float(out[column])) if out[column] else 0
        except ValueError:
            out[column] = 0
    for column in ("latitude", "longitude"):
        try:
            out[column] = float(out[column]) if out[column] else None
        except ValueError:
            out[column] = None
        if out[column] == 0:
            out[column] = None
    if out["latitude"] is None or out["longitude"] is None:
        out["latitude"] = out["longitude"] = None
        stats["no_location"] += 1
    if out["borough"] is None:
        stats["no_borough"] += 1

    vehicles = []
    for n in range(1, MAX_VEHICLES + 1):
        vehicle_type = get(f"VEHICLE TYPE CODE {n}")
        factor = get(f"CONTRIBUTING FACTOR VEHICLE {n}")
        if vehicle_type or factor:
            vehicles.append((out["collision_id"], n, vehicle_type, factor))

    return tuple(out[c] for c, _, _ in CRASH_COLUMNS), vehicles


def load(csv_path, db_path):
    csv_path = Path(csv_path).expanduser()
    db_path = Path(db_path)
    if db_path.exists():
        db_path.unlink()   # rebuild from scratch so a rerun never duplicates rows

    conn = sqlite3.connect(db_path)
    column_sql = ",\n    ".join(f"{c} {t}" for c, t, _ in CRASH_COLUMNS)
    conn.execute(f"CREATE TABLE crashes (\n    {column_sql}\n)")
    conn.execute("""CREATE TABLE vehicles (
    collision_id TEXT NOT NULL REFERENCES crashes(collision_id),
    vehicle_number INTEGER NOT NULL,
    vehicle_type TEXT,
    contributing_factor TEXT,
    PRIMARY KEY (collision_id, vehicle_number)
)""")

    stats = {"read": 0, "loaded": 0, "duplicate_keys": 0, "skipped_bad_row": 0,
             "no_borough": 0, "no_location": 0, "vehicles": 0}
    insert_crash = f"INSERT INTO crashes VALUES ({', '.join('?' * len(CRASH_COLUMNS))})"
    insert_vehicle = "INSERT INTO vehicles VALUES (?, ?, ?, ?)"

    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        pos = find_headers(next(reader))
        for raw in reader:
            stats["read"] += 1
            converted = convert_row(raw, pos, stats)
            if converted is None:
                continue
            crash, vehicles = converted
            try:
                conn.execute(insert_crash, crash)
            except sqlite3.IntegrityError:   # same collision_id seen before
                stats["duplicate_keys"] += 1
                continue
            conn.executemany(insert_vehicle, vehicles)
            stats["loaded"] += 1
            stats["vehicles"] += len(vehicles)

    for table, column in [("crashes", "crash_date"), ("crashes", "borough"),
                          ("crashes", "zip_code"), ("vehicles", "contributing_factor"),
                          ("vehicles", "vehicle_type")]:
        conn.execute(f"CREATE INDEX idx_{table}_{column} ON {table}({column})")
    conn.commit()
    first, last = conn.execute("SELECT MIN(crash_date), MAX(crash_date) FROM crashes").fetchone()
    conn.close()

    print(f"Loaded {stats['loaded']:,} crashes and {stats['vehicles']:,} vehicles into "
          f"{db_path} ({first} to {last}).")
    print(f"  CSV rows read:               {stats['read']:,}")
    print(f"  Skipped (bad id/date/time):  {stats['skipped_bad_row']:,}")
    print(f"  Duplicate collision IDs:     {stats['duplicate_keys']:,}")
    print(f"  No borough recorded:         {stats['no_borough']:,}")
    print(f"  No usable location (0,0):    {stats['no_location']:,}")
    return stats


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    load(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "nyc_crashes.db")
