# Lake tests; posting() builds one raw row, and the fixtures run the layers on small invented postings.
from datetime import UTC, datetime, timedelta
import os
import shutil
from uuid import uuid4

import duckdb
from psycopg import sql
import pytest

from evals.data import ROOT as EVALS, load
from jagent import cli, lake
from jagent.db import connect

NOW = datetime(2027, 1, 2, 12, tzinfo=UTC)


def posting(number, title="Data Engineer", description="Python", seen=NOW, **changes):
    row = {name: None for name in lake.BRONZE_COLUMNS}
    return row | {"source": "sample", "source_id": str(number), "title": title, "company": f"Company {number}",
                  "dedupe_key": f"company {number} {title.lower()}", "description": description,
                  "first_seen": seen, "last_seen": seen} | changes


def read(path, columns="*", order="ALL"):
    return duckdb.sql(f"SELECT {columns} FROM read_parquet('{path}') ORDER BY {order}").fetchall()


def skills_in(tmp_path, description):
    lake.write_bronze([posting(1, description=description)], "2027-01-02", tmp_path)
    lake.build(tmp_path, NOW)
    return read(tmp_path / "silver/postings.parquet", "skills")[0][0]


@pytest.mark.parametrize("description,expected", [
    ("<li>Python, SQL</li><li>Apache Spark and dbt</li>", ["Python", "SQL", "Spark", "dbt"]),
    ("Built with Spark/Kafka, PySpark a plus", ["Kafka", "Spark"]),
    ("<p>Nice team. Spark your curiosity, be the glue, work on a bedrock of trust.</p>", []),
    ("We are a MySQL shop storing rags", []),
    ('<a href="https://aws.example/azure">Apply</a>', []),
    ("CI / CD on Amazon Web Services&nbsp;and GCP", ["AWS", "CI/CD", "Google Cloud"]),
])
def test_skills_come_from_the_words_a_reader_sees(tmp_path, description, expected):
    assert sorted(skills_in(tmp_path, description)) == sorted(expected)


@pytest.mark.parametrize("title,role", [
    ("Senior Data Engineer (AI-Native)", "data_engineer"), ("Analytics Engineer", "data_engineer"),
    ("Data Scientist / AI Engineer", "ml_engineer"), ("MLOps Engineer", "ml_engineer"),
    ("AI Agent Engineer", "ai_engineer"), ("Generative AI Engineer", "ai_engineer"),
    ("Real Estate Agent", "other"), ("Email Marketer", "other"),
])
def test_role_comes_from_the_title(tmp_path, title, role):
    lake.write_bronze([posting(1, title=title)], "2027-01-02", tmp_path)
    lake.build(tmp_path, NOW)
    assert read(tmp_path / "silver/postings.parquet", "role") == [(role,)]


def test_gold_counts_jobs_once_and_keeps_zeros(tmp_path):
    december = NOW - timedelta(days=20)
    lake.write_bronze([
        posting(1, description="Python and Airflow", seen=december),
        posting(2, description="Python"), posting(3, description="Java"),
        posting(4, description=None),
        # The same job from a second source must not count twice.
        posting(9, description="Python", source="other", dedupe_key="company 2 data engineer"),
    ], "2027-01-02", tmp_path)
    assert lake.build(tmp_path, NOW) == {"bronze": 5, "silver": 4, "gold": 2 * len(lake_skills())}
    gold = {(str(month), skill): (named, total) for month, skill, named, total in read(
        tmp_path / "gold/skill_demand.parquet", "month, skill, postings_with_skill, postings")}
    assert gold["2026-12-01", "Airflow"] == (1, 1)
    assert gold["2027-01-01", "Airflow"] == (0, 2)
    assert gold["2027-01-01", "Python"] == (1, 2)
    assert lake.skill_demand(tmp_path)[0] == ("Python", 2, 3, pytest.approx(2 / 3))
    assert lake.skill_demand(tmp_path, ["ai_engineer"]) == []


def lake_skills():
    return lake.json.loads((lake.HERE / "skills.json").read_text())


def test_a_second_run_on_the_same_day_replaces_that_day(tmp_path):
    for _ in range(2):
        lake.write_bronze([posting(1), posting(2)], "2027-01-02", tmp_path)
    assert lake.build(tmp_path, NOW)["bronze"] == 2


def test_later_versions_update_a_job_but_never_erase_its_text_or_first_date(tmp_path):
    start = NOW - timedelta(days=2)
    lake.write_bronze([posting(1, description="Python", seen=start)], "2026-12-31", tmp_path)
    lake.write_bronze([posting(1, description="Python and SQL", seen=start, last_seen=start + timedelta(days=1))],
                      "2027-01-01", tmp_path)
    lake.write_bronze([posting(1, description=None, seen=start, last_seen=NOW)], "2027-01-02", tmp_path)
    lake.build(tmp_path, NOW)
    assert read(tmp_path / "silver/postings.parquet", "skills, first_seen, last_seen") == [
        (["Python", "SQL"], start.replace(tzinfo=None), NOW.replace(tzinfo=None))]


@pytest.mark.parametrize("bad,message", [
    ([posting(2, source_id=None, dedupe_key=None)], "without a source or ID"),
    ([posting(2, seen=NOW + timedelta(days=1))], "in the future"),
    ([posting(2, first_seen=None)], "first seen is missing"),
    ([posting(2, description=""), posting(3, description="<br>")], "no text"),
])
def test_bad_data_is_named_and_the_last_good_files_stay(tmp_path, bad, message):
    lake.write_bronze([posting(1)], "2027-01-01", tmp_path)
    lake.build(tmp_path, NOW)
    published = {path: path.read_bytes() for path in tmp_path.glob("[sg]*/*.parquet")}
    assert len(published) == 2
    lake.write_bronze(bad, "2027-01-02", tmp_path)
    with pytest.raises(ValueError, match=message):
        lake.build(tmp_path, NOW)
    assert {path: path.read_bytes() for path in tmp_path.glob("[sg]*/*.parquet")} == published


@pytest.mark.parametrize("original,broken,message", [
    ("FROM jobs;", "FROM jobs WHERE title <> 'Data Engineer';", "job lost between bronze and silver"),
    ("FROM jobs;", "FROM (FROM jobs UNION ALL FROM jobs);", "job listed twice"),
])
def test_a_mistake_in_the_silver_query_is_caught(tmp_path, monkeypatch, original, broken, message):
    code = tmp_path / "code"
    shutil.copytree(lake.HERE, code)
    silver = (code / "silver.sql").read_text()
    assert original in silver
    (code / "silver.sql").write_text(silver.replace(original, broken))
    monkeypatch.setattr(lake, "HERE", code)
    lake.write_bronze([posting(1), posting(2, title="ML Engineer")], "2027-01-02", tmp_path)
    with pytest.raises(ValueError, match=message):
        lake.build(tmp_path, NOW)


def test_watermark_ignores_the_day_being_rewritten(tmp_path):
    assert lake.watermark("2027-01-01", tmp_path) is None
    lake.write_bronze([posting(1, seen=NOW - timedelta(days=1))], "2027-01-01", tmp_path)
    lake.write_bronze([posting(1)], "2027-01-02", tmp_path)
    assert lake.watermark("2027-01-02", tmp_path) == (NOW - timedelta(days=1)).replace(tzinfo=None)


def test_empty_lake_and_missing_counts_say_what_to_run(tmp_path):
    with pytest.raises(ValueError, match="jagent run"):
        lake.build(tmp_path, NOW)
    with pytest.raises(ValueError, match="jagent lake"):
        lake.skill_demand(tmp_path)


def test_runs_on_the_anonymised_postings_used_by_the_evaluation(tmp_path):
    saved = [load(path) for path in sorted((EVALS / "postings").glob("*.fixture"))]
    rows = [posting(item["id"], title=item["title"], description=item["description"]) for item in saved]
    assert lake.write_bronze(rows, "2027-01-02", tmp_path) == len(saved)
    assert lake.build(tmp_path, NOW)["silver"] == len(saved)
    assert dict(row[:2] for row in lake.skill_demand(tmp_path, [*lake.ROLES, "other"]))["Python"] > 0


def test_cli_prints_the_counts(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LAKE_DIR", str(tmp_path))
    monkeypatch.setattr(cli.lake, "extract", lambda day, folder: folder.mkdir(exist_ok=True) or 0)
    monkeypatch.setattr("sys.argv", ["jagent", "lake"])
    assert cli.main() == 1
    assert "lake is empty" in capsys.readouterr().out
    monkeypatch.setattr(cli.lake, "extract", lambda day, folder: lake.write_bronze(
        [posting(1, seen=datetime.now(UTC) - timedelta(hours=1))], day, folder))
    assert cli.main() == 0
    monkeypatch.setattr("sys.argv", ["jagent", "skills", "--role", "data_engineer"])
    assert cli.main() == 0
    output = capsys.readouterr().out
    assert "1 data_engineer postings" in output and "Python" in output and "Kafka" not in output


def test_extract_copies_only_new_rows_and_no_private_columns(tmp_path, monkeypatch):
    if os.environ.get("JAGENT_TEST_POSTGRES") != "1":
        pytest.skip("Set JAGENT_TEST_POSTGRES=1 to read from a private test schema")
    name = "lake_" + uuid4().hex
    with connect() as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
        connection.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(name)))
        try:
            connection.execute((lake.HERE.parent.parent / "schema.sql").read_text())
            insert = """INSERT INTO postings (source, source_id, title, locations, description, first_seen, last_seen)
                        VALUES ('sample', %s, 'Data Engineer', %s, %s, %s, %s)"""
            yesterday = NOW - timedelta(days=1)
            connection.execute(insert, ("1", ["Tirana", 'A "quoted", place'], 'Python\n\\ "SQL" ë', yesterday, yesterday))
            connection.commit()
            monkeypatch.setattr(lake, "connect", lambda: SchemaConnection(name))
            assert lake.extract("2027-01-01", tmp_path) == 1
            assert lake.extract("2027-01-02", tmp_path) == 0
            connection.execute(insert, ("2", None, None, NOW, NOW))
            connection.commit()
            assert lake.extract("2027-01-02", tmp_path) == 1
        finally:
            connection.rollback()
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))
            connection.commit()
    first = tmp_path / "bronze/postings/day=2027-01-01/postings.parquet"
    assert read(first, "locations, description, last_seen") == [
        (["Tirana", 'A "quoted", place'], 'Python\n\\ "SQL" ë', yesterday.replace(tzinfo=None))]
    assert {row[0] for row in duckdb.sql(f"DESCRIBE SELECT * FROM read_parquet('{first}', hive_partitioning=false)")
            .fetchall()} == set(lake.BRONZE_COLUMNS)


class SchemaConnection:
    # Opens the test database on the private schema, the way jagent.db.connect opens the real one.
    def __init__(self, name):
        self.connection = connect()
        self.connection.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(name)))

    def __enter__(self):
        return self.connection.__enter__()

    def __exit__(self, *error):
        return self.connection.__exit__(*error)
