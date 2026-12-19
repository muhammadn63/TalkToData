"""Build small copies of the NYC databases so they can be included in the repo.

GitHub refuses files over 100 MB, so the repo ships slimmer copies in demo_data/,
and the app works with the NYC data right after cloning:
- nyc311.db: same rows, but long free-text and rarely used columns are dropped
  (resolution text, addresses, full agency names, ...).
- nyc_crashes.db: copied as is (it is already small).

Usage (after load_311.py and load_crashes.py have built the full databases):
    python make_demo_dbs.py
"""
import sqlite3
from pathlib import Path

OUT = Path("demo_data")
KEEP_311 = [
    "unique_key", "created_date", "closed_date", "agency",
    "complaint_type", "descriptor", "incident_zip", "borough",
    "status", "open_data_channel_type", "hours_to_close",
]


def size_mb(path):
    return path.stat().st_size / 1_000_000


def copy_db(source, target, tables):
    """tables: {table_name: list of columns to keep, or None for all}."""
    if target.exists():
        target.unlink()
    conn = sqlite3.connect(target)
    conn.execute("ATTACH DATABASE ? AS src", (str(source),))   # only read from
    for table, columns in tables.items():
        create_sql = conn.execute(
            "SELECT sql FROM src.sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()[0]
        if columns is None:
            conn.execute(create_sql)
            conn.execute(f"INSERT INTO main.{table} SELECT * FROM src.{table}")
        else:
            info = {r[1]: (r[2], r[5]) for r in conn.execute(f"PRAGMA src.table_info({table})")}
            cols = ", ".join(
                f"{c} {info[c][0]}" + (" PRIMARY KEY" if info[c][1] else "") for c in columns
            )
            conn.execute(f"CREATE TABLE {table} ({cols})")
            names = ", ".join(columns)
            conn.execute(f"INSERT INTO main.{table} SELECT {names} FROM src.{table}")
        # keep the indexes whose columns survived
        for (index_sql,) in conn.execute(
            "SELECT sql FROM src.sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
            (table,),
        ).fetchall():
            column = index_sql.rsplit("(", 1)[1].rstrip(")")
            if columns is None or column in columns:
                conn.execute(index_sql)
    conn.commit()
    conn.execute("DETACH DATABASE src")
    conn.execute("VACUUM")
    conn.close()


def main():
    OUT.mkdir(exist_ok=True)
    jobs = [
        (Path("nyc311.db"), OUT / "nyc311.db", {"service_requests": KEEP_311}),
        (Path("nyc_crashes.db"), OUT / "nyc_crashes.db", {"crashes": None, "vehicles": None}),
    ]
    for source, target, tables in jobs:
        if not source.exists():
            print(f"Skipping {source}: not found (build it with its load_*.py script).")
            continue
        copy_db(source.resolve(), target, tables)
        flag = "  <-- too big for GitHub" if size_mb(target) > 95 else ""
        print(f"{target}: {size_mb(target):.1f} MB (full version {size_mb(source):.1f} MB){flag}")


if __name__ == "__main__":
    main()
