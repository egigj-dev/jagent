# Skill-demand lake: copies postings out of Postgres into Parquet files and counts the skills they ask for.
# lake_dir() holds three layers: bronze (raw rows, one folder per day), silver (one clean row per job) and
# gold (counts per month, role and skill). New silver and gold files replace the old ones only after every
# check in checks.sql passes. Only the public postings table is read, never the profile, matches or reviews.
from datetime import UTC, datetime
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb
from psycopg.rows import dict_row

from jagent.db import connect
from jagent.settings import env_value

HERE = Path(__file__).resolve().parent
ROLES = ("data_engineer", "ml_engineer", "ai_engineer")
# Column types of a bronze file; timestamps are stored in UTC without an offset.
BRONZE_COLUMNS = {
    "source": "VARCHAR", "source_id": "VARCHAR", "url": "VARCHAR", "company": "VARCHAR",
    "title": "VARCHAR", "locations": "VARCHAR[]", "remote": "BOOLEAN", "posted_at": "TIMESTAMP",
    "dedupe_key": "VARCHAR", "description": "VARCHAR", "first_seen": "TIMESTAMP", "last_seen": "TIMESTAMP",
}


def lake_dir():
    return Path(env_value("LAKE_DIR") or HERE.parent.parent / "lake")


def to_json(value):
    return value.astimezone(UTC).replace(tzinfo=None).isoformat() if isinstance(value, datetime) else value


def save_parquet(db, table, work, target):
    # Written aside first: a rename is all-or-nothing, so a reader never sees half a file.
    temporary = Path(work) / target.name
    db.execute(f"COPY {table} TO '{temporary}' (FORMAT parquet, COMPRESSION zstd)")
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(temporary, target)


def write_bronze(rows, day, lake):
    # Writing the same day again replaces that day's file, so a repeated run cannot count a posting twice.
    lake.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=lake) as work:
        raw = Path(work) / "rows.jsonl"
        written = 0
        with raw.open("w") as file:
            for row in rows:
                file.write(json.dumps({name: to_json(row[name]) for name in BRONZE_COLUMNS}) + "\n")
                written += 1
        if written:
            with duckdb.connect() as db:
                columns = ", ".join(f"{name}: '{kind}'" for name, kind in BRONZE_COLUMNS.items())
                save_parquet(db, f"(FROM read_json('{raw}', columns = {{{columns}}}))", work,
                             lake / f"bronze/postings/day={day}/postings.parquet")
    return written


def watermark(day, lake):
    # The newest last_seen saved before this day; None on the first run, which copies everything.
    files = [str(path) for path in sorted(lake.glob("bronze/postings/day=*/postings.parquet"))
             if path.parent.name < f"day={day}"]
    if not files:
        return None
    with duckdb.connect() as db:
        return db.execute("SELECT max(last_seen) FROM read_parquet(?)", [files]).fetchone()[0]


def extract(day, lake):
    since = watermark(day, lake)
    query = f"SELECT {', '.join(BRONZE_COLUMNS)} FROM postings"
    values = ()
    if since:
        query, values = query + " WHERE last_seen > %s", (since.replace(tzinfo=UTC),)
    # A named cursor streams rows from the server instead of loading every description into memory.
    with connect() as connection, connection.cursor(name="lake", row_factory=dict_row) as cursor:
        return write_bronze(cursor.execute(query, values), day, lake)


def build(lake, now=None):
    # Raises ValueError, and leaves the published files alone, when a check finds bad rows.
    days = "bronze/postings/day=*/postings.parquet"
    if not list(lake.glob(days)):
        raise ValueError("The lake is empty: run `jagent run` first, then `jagent lake`.")
    with duckdb.connect() as db, TemporaryDirectory(dir=lake) as work:
        db.execute("CREATE TABLE settings AS SELECT ?::TIMESTAMP AS now",
                   [(now or datetime.now(UTC)).replace(tzinfo=None)])
        db.execute("CREATE TABLE patterns (name VARCHAR, pattern VARCHAR)")
        db.executemany("INSERT INTO patterns VALUES (?, ?)",
                       list(json.loads((HERE / "skills.json").read_text()).items()))
        db.execute(f"CREATE VIEW bronze AS FROM read_parquet('{lake / days}')")
        for layer in ("silver", "gold"):
            db.execute((HERE / f"{layer}.sql").read_text())
        failed = db.execute((HERE / "checks.sql").read_text()).fetchall()
        if failed:
            details = "; ".join(f"{name} ({bad_rows} bad rows)" for name, bad_rows in failed)
            raise ValueError(f"Not published, the last good files stay in place: {details}")
        save_parquet(db, "silver", work, lake / "silver/postings.parquet")
        save_parquet(db, "gold", work, lake / "gold/skill_demand.parquet")
        return {layer: db.execute(f"SELECT count(*) FROM {layer}").fetchone()[0]
                for layer in ("bronze", "silver", "gold")}


def skill_demand(lake, roles=ROLES):
    # Returns (skill, postings that name it, all postings with text, share), most requested first.
    gold = lake / "gold/skill_demand.parquet"
    if not gold.exists():
        raise ValueError("No skill counts yet: run `jagent lake` first.")
    with duckdb.connect() as db:
        return db.execute("""
            SELECT skill, sum(postings_with_skill)::INT, sum(postings)::INT,
                   sum(postings_with_skill) / sum(postings)
            FROM read_parquet(?) WHERE list_contains(?, role)
            GROUP BY skill ORDER BY 2 DESC, skill
        """, [str(gold), list(roles)]).fetchall()
