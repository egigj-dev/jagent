# Runner isolation test; recorded holds audit rows from failed and successful sources.
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from jagent import runner
from jagent.filters import passes_filters
from jagent.models import Posting
from jagent.db import connect


def test_failing_source_does_not_stop_others(monkeypatch):
    recorded = []

    def fail():
        raise RuntimeError("Source unavailable")

    monkeypatch.setattr(runner, "SOURCES", {"broken": fail, "working": lambda: []})
    monkeypatch.setattr(runner, "connect", lambda: nullcontext(None))
    monkeypatch.setattr(runner, "ats_companies", lambda: [])
    monkeypatch.setattr(runner, "record_run", lambda connection, result:
                        recorded.append(result.copy()))
    results = runner.run()
    assert [result["status"] for result in results] == ["error", "ok"]
    assert recorded == results
    assert recorded[0]["error"] == "Source unavailable"
    assert recorded[0]["new"] == 0
    assert recorded[1]["error"] is None


@pytest.mark.parametrize("sources", [("one", "one"), ("one", "two")])
def test_duplicate_jobs_save_as_one_row(sources):
    rows = []

    def execute(query, params=None):
        result = Mock()
        if "WHERE dedupe_key = %s" in query:
            row = next((row for row in rows if row["dedupe_key"] == params[0]), None)
            result.fetchone.return_value = (
                row["id"], row["url"], row["other_urls"], row["locations"]
            ) if row else None
        elif "INSERT INTO postings" in query:
            rows.append({**params, "id": len(rows) + 1})
            result.fetchone.return_value = (rows[-1]["id"],)
        elif "SET other_urls" in query:
            row = next(row for row in rows if row["id"] == params["id"])
            row.update(other_urls=params["other_urls"], locations=params["locations"],
                       remote=params["remote"])
        else:
            raise AssertionError(query)
        return result

    connection = Mock()
    connection.execute.side_effect = execute
    postings = [
        Posting(
            source=sources[0], source_id="first", url="https://one.example/job",
            company="Example, Inc.", title="Senior  Engineer", locations=["Berlin"],
        ),
        Posting(
            source=sources[1], source_id="second", url="https://two.example/job",
            company="example inc", title="Senior Engineer!", locations=["Remote"],
            remote=True,
        ),
    ]
    assert runner.save_postings(
        connection, postings, datetime(2026, 10, 5, tzinfo=UTC)
    ) == 1
    assert len(rows) == 1
    assert rows[0]["other_urls"] == ["https://two.example/job"]
    assert rows[0]["locations"] == ["Berlin", "Remote"]
    assert rows[0]["remote"] is True


@pytest.mark.parametrize("existing_remote", [None, False, True])
def test_duplicate_with_null_remote_in_postgres(existing_remote):
    if os.environ.get("JAGENT_TEST_POSTGRES") != "1":
        pytest.skip("Set JAGENT_TEST_POSTGRES=1 to test persistence in a temporary table")
    with connect() as connection:
        connection.execute("""
            CREATE TEMP TABLE postings (
                id serial PRIMARY KEY, source text, source_id text, url text,
                company text, title text, locations text[], remote bool,
                posted_at timestamptz, expires_at timestamptz, dedupe_key text,
                other_urls text[], description text, first_seen timestamptz,
                last_seen timestamptz, UNIQUE(source, source_id)
            )
        """)
        first = Posting(
            source="hn_hiring", source_id="49922593",
            company="Company def3735d7a0d (Series B)", title="ONSITE",
            url="https://news.ycombinator.com/item?id=49922593",
            locations=["London"], remote=existing_remote,
        )
        duplicate = first.model_copy(update={
            "source_id": "duplicate", "url": "https://example.com/job",
            "locations": ["Berlin"], "remote": None,
        })
        first_seen = datetime(2026, 10, 11, tzinfo=UTC)
        last_seen = datetime(2026, 10, 12, tzinfo=UTC)
        assert runner.save_postings(connection, [first], first_seen) == 1
        assert runner.save_postings(connection, [duplicate], last_seen) == 0
        assert connection.execute(
            "SELECT remote, other_urls, locations, first_seen, last_seen FROM postings"
        ).fetchall() == [(
            existing_remote, [duplicate.url], ["London", "Berlin"],
            first_seen, last_seen,
        )]


@pytest.mark.parametrize("source", sorted(runner.SOURCES) + [
    "ats:greenhouse:example", "ats:lever:example", "ats:ashby:example",
    "ats:smartrecruiters:example",
])
def test_reimport_refreshes_deadline_and_restores_matching_eligibility(source):
    if os.environ.get("JAGENT_TEST_POSTGRES") != "1":
        pytest.skip("Set JAGENT_TEST_POSTGRES=1 to test reimports in a temporary table")
    with connect() as connection:
        schema = (Path(__file__).resolve().parent.parent / "schema.sql").read_text()
        start = schema.index("CREATE TABLE IF NOT EXISTS postings (")
        statement = schema[start:schema.index(";", start) + 1]
        connection.execute(statement.replace("CREATE TABLE IF NOT EXISTS", "CREATE TEMP TABLE"))
        now = datetime.now(UTC)
        first_seen = now - timedelta(days=40)
        posting = Posting(
            source=source, source_id="1", company="Example", title="Engineer",
            locations=["Albania"], expires_at=now - timedelta(days=12),
        )
        filters = {"countries": ["albania"], "remote_regions": [],
                   "remote_excluded": [], "exclude_title_keywords": []}
        assert runner.save_postings(connection, [posting], first_seen) == 1
        expires_at, = connection.execute("SELECT expires_at FROM postings").fetchone()
        assert not passes_filters(
            {**posting.model_dump(), "expires_at": expires_at, "first_seen": first_seen},
            filters, now,
        )

        refreshed = posting.model_copy(update={"expires_at": now + timedelta(days=19)})
        assert runner.save_postings(connection, [refreshed], now) == 0
        assert connection.execute(
            "SELECT expires_at, first_seen, last_seen FROM postings"
        ).fetchall() == [(refreshed.expires_at, first_seen, now)]
        expires_at, = connection.execute("SELECT expires_at FROM postings").fetchone()
        assert passes_filters(
            {**posting.model_dump(), "expires_at": expires_at, "first_seen": first_seen},
            filters, now,
        )


def test_duplicate_without_deadline_keeps_known_deadline():
    if os.environ.get("JAGENT_TEST_POSTGRES") != "1":
        pytest.skip("Set JAGENT_TEST_POSTGRES=1 to test duplicate merges in a temporary table")
    with connect() as connection:
        schema = (Path(__file__).resolve().parent.parent / "schema.sql").read_text()
        start = schema.index("CREATE TABLE IF NOT EXISTS postings (")
        statement = schema[start:schema.index(";", start) + 1]
        connection.execute(statement.replace("CREATE TABLE IF NOT EXISTS", "CREATE TEMP TABLE"))
        now = datetime.now(UTC)
        deadline = now + timedelta(days=10)
        first = Posting(source="kosovajob", source_id="1", company="Example", title="Engineer",
                        url="https://one.example/job", expires_at=deadline)
        # The same job on a board that publishes no deadline.
        duplicate = first.model_copy(update={"source": "djinni", "url": "https://two.example/job",
                                             "expires_at": None})
        assert runner.save_postings(connection, [first], now) == 1
        assert runner.save_postings(connection, [duplicate], now) == 0
        assert connection.execute("SELECT expires_at, other_urls FROM postings").fetchall() == [
            (deadline, [duplicate.url]),
        ]


# What a listing shows for a job whose full ad is already stored: StaffAl's sitemap has a title guessed from the
# address and no company; KosovaJob's cards can word the title differently from the ad page.
@pytest.mark.parametrize("listing", [
    {"source": "staffal", "title": "Engineer Tirane", "company": None},
    {"source": "kosovajob", "title": "Engineer (m/f)", "company": "Example"},
])
def test_listing_without_description_keeps_the_stored_ad(listing):
    if os.environ.get("JAGENT_TEST_POSTGRES") != "1":
        pytest.skip("Set JAGENT_TEST_POSTGRES=1 to test reimports in a temporary table")
    with connect() as connection:
        schema = (Path(__file__).resolve().parent.parent / "schema.sql").read_text()
        start = schema.index("CREATE TABLE IF NOT EXISTS postings (")
        statement = schema[start:schema.index(";", start) + 1]
        connection.execute(statement.replace("CREATE TABLE IF NOT EXISTS", "CREATE TEMP TABLE"))
        now = datetime.now(UTC)
        later = now + timedelta(days=1)
        full = Posting(source=listing["source"], source_id="1", url="https://one.example/job", company="Example",
                       title="Engineer", locations=["Tirane", "Albania"], remote=True, description="The full ad",
                       posted_at=now - timedelta(days=2), expires_at=now + timedelta(days=10))
        seen_again = Posting(**listing, source_id="1", url=full.url, locations=["Albania"], remote=False)
        stored = "SELECT company, title, locations, remote, description, posted_at, dedupe_key FROM postings"
        assert runner.save_postings(connection, [full], now) == 1
        before = connection.execute(stored).fetchall()
        assert runner.save_postings(connection, [seen_again], later) == 0
        assert connection.execute(stored).fetchall() == before
        assert connection.execute("SELECT expires_at, last_seen FROM postings").fetchall() == [
            (full.expires_at, later),
        ]

        # A deadline on the listing still counts, and a complete ad still replaces everything.
        extended = seen_again.model_copy(update={"expires_at": now + timedelta(days=30)})
        runner.save_postings(connection, [extended], later)
        assert connection.execute("SELECT expires_at, description FROM postings").fetchall() == [
            (extended.expires_at, "The full ad"),
        ]
        edited = full.model_copy(update={"title": "Senior Engineer", "description": "The edited ad"})
        runner.save_postings(connection, [edited], later)
        assert connection.execute("SELECT title, description FROM postings").fetchall() == [
            ("Senior Engineer", "The edited ad"),
        ]


def test_backfill_moves_references_to_kept_posting():
    if os.environ.get("JAGENT_TEST_POSTGRES") != "1":
        pytest.skip("Set JAGENT_TEST_POSTGRES=1 to test the backfill in temporary tables")
    with connect() as connection:
        schema = (Path(__file__).resolve().parent.parent / "schema.sql").read_text()
        for name in ("postings", "profile", "matches", "posting_analysis", "reviews"):
            start = schema.index(f"CREATE TABLE IF NOT EXISTS {name} (")
            statement = schema[start:schema.index(";", start) + 1]
            connection.execute(statement.replace("CREATE TABLE IF NOT EXISTS", "CREATE TEMP TABLE"))
        earlier = datetime(2026, 10, 1, tzinfo=UTC)
        later = datetime(2026, 10, 2, tzinfo=UTC)
        # Posting 1 is kept (seen first); posting 2 is the same job and gets merged into it.
        connection.execute("""
            INSERT INTO postings (id, source, source_id, company, title, url, first_seen) VALUES
                (1, 'one', '1', 'Example', 'Engineer', 'https://one.example/job', %s),
                (2, 'two', '2', 'Example', 'Engineer', 'https://two.example/job', %s)
        """, (earlier, later))
        connection.execute("INSERT INTO profile (id, text) VALUES (1, 'p1'), (2, 'p2')")
        connection.execute("INSERT INTO matches (posting_id, profile_id, similarity) "
                           "VALUES (1, 1, 0.7), (2, 1, 0.6), (2, 2, 0.8)")
        connection.execute("INSERT INTO posting_analysis (posting_id, seniority, model) VALUES (2, 'mid', 'model-x')")
        connection.execute("INSERT INTO reviews (posting_id, action, reason, decided_at) "
                           "VALUES (1, 'skip', 'other', %s), (2, 'apply', NULL, %s)", (earlier, later))
        runner.backfill_dedupe(connection)
        assert connection.execute("SELECT id, other_urls FROM postings").fetchall() == [
            (1, ["https://two.example/job"]),
        ]
        # The kept posting's own match wins; a match for another profile moves over.
        assert connection.execute(
            "SELECT posting_id, profile_id, similarity FROM matches ORDER BY profile_id"
        ).fetchall() == [(1, 1, 0.7), (1, 2, 0.8)]
        assert connection.execute("SELECT posting_id, seniority FROM posting_analysis").fetchall() == [
            (1, "mid"),
        ]
        # The later decision wins.
        assert connection.execute("SELECT posting_id, action, decided_at FROM reviews").fetchall() == [
            (1, "apply", later),
        ]


def test_source_failure_preserves_successful_postings(monkeypatch):
    if os.environ.get("JAGENT_TEST_POSTGRES") != "1":
        pytest.skip("Set JAGENT_TEST_POSTGRES=1 to test source isolation in temporary tables")
    with connect() as connection:
        schema = (Path(__file__).resolve().parent.parent / "schema.sql").read_text()
        for name in ("postings", "source_runs", "ats_companies"):
            start = schema.index(f"CREATE TABLE IF NOT EXISTS {name} (")
            statement = schema[start:schema.index(";", start) + 1]
            connection.execute(statement.replace("CREATE TABLE IF NOT EXISTS", "CREATE TEMP TABLE"))
        monkeypatch.setattr(runner, "connect", lambda: nullcontext(connection))

        def fail():
            raise RuntimeError("Source unavailable")

        posting = Posting(source="working", source_id="1", title="Engineer",
                          company="Example", url="https://example.com/job")
        monkeypatch.setattr(runner, "SOURCES", {
            "broken": fail, "working": lambda: [posting],
        })
        results = runner.run()
        assert [result["status"] for result in results] == ["error", "ok"]
        assert connection.execute("SELECT source, source_id, title FROM postings").fetchall() == [
            ("working", "1", "Engineer"),
        ]
        assert connection.execute(
            "SELECT source, status, fetched, new, error FROM source_runs ORDER BY id"
        ).fetchall() == [
            ("broken", "error", 0, 0, "Source unavailable"),
            ("working", "ok", 1, 1, None),
        ]
        assert all(result["finished_at"] >= result["started_at"] for result in results)
