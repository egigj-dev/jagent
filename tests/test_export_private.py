# Private export tests; temporary tables built from schema.sql stand in for the database, and a throwaway
# git repository stands in for the checkout so the gitignore guard can be exercised.
# The reviews table holds: 1,11,13 apply; 2,3,4 fit skips; 5-8 rule skips; 9 later; 10 apply without analysis.
from contextlib import nullcontext
import os
from pathlib import Path
import subprocess

import pytest

from evals import export_private, fit_eval, record_fit
from evals.data import job_text, load, load_profile
from jagent import analysis
from jagent.db import connect
from jagent.graph import FitScore

SCHEMA = (Path(__file__).resolve().parent.parent / "schema.sql").read_text()
PROFILE = "## Engineering\nReal profile text.\n## Goals\nLine two."


@pytest.fixture
def review_db():
    if os.environ.get("JAGENT_TEST_POSTGRES") != "1":
        pytest.skip("Set JAGENT_TEST_POSTGRES=1 to test the private export in temporary tables")
    with connect() as connection:
        for name in ("postings", "profile", "profile_sections", "matches", "posting_analysis", "reviews"):
            start = SCHEMA.index(f"CREATE TABLE IF NOT EXISTS {name} (")
            statement = SCHEMA[start:SCHEMA.index(";", start) + 1]
            connection.execute(statement.replace("CREATE TABLE IF NOT EXISTS", "CREATE TEMP TABLE"))
        connection.execute("ALTER TABLE matches ADD COLUMN explanation text")
        connection.execute("INSERT INTO profile (text, filters) VALUES ('Old profile', '{}'), (%s, '{}')", (PROFILE,))
        for posting_id in range(1, 14):
            connection.execute(
                "INSERT INTO postings (id, source, source_id, title, company, locations, description, url) "
                "VALUES (%s, 's', %s, %s, 'Acme Real GmbH', '{Remote}', %s, 'https://example.com/job')",
                (posting_id, str(posting_id), f"Job {posting_id}", f"Description {posting_id}"))
            if posting_id != 10:
                connection.execute(
                    "INSERT INTO posting_analysis (posting_id, seniority, required_languages, employment_types, "
                    "salary, evidence, model) VALUES (%s, 'mid', '{English}', '{full_time}', "
                    "'{\"min\": 50, \"max\": 60, \"currency\": \"EUR\", \"period\": \"year\"}', "
                    "'{\"seniority\": \"mid\"}', 'm')", (posting_id,))
            if posting_id != 13:
                connection.execute("INSERT INTO matches (posting_id, profile_id, explanation) VALUES (%s, 2, 'Explained.')",
                                   (posting_id,))
        # Posting 11 has no title, company, description or locations at all.
        connection.execute("UPDATE postings SET title=NULL, company=NULL, description=NULL, locations=NULL WHERE id=11")
        for posting_id, action, reason, note in [
            (1, "apply", None, None), (2, "skip", "too_senior", "Needs ten years"), (3, "skip", "irrelevant", None),
            (4, "skip", "other", None), (5, "skip", "location", None), (6, "skip", "language", None),
            (7, "skip", "contract", None), (8, "skip", "salary", None), (9, "later", None, None),
            (10, "apply", None, None), (11, "apply", None, "  Dream role  "), (13, "apply", None, None)]:
            connection.execute("INSERT INTO reviews (posting_id, action, reason, note) VALUES (%s, %s, %s, %s)",
                               (posting_id, action, reason, note))
        connection.commit()
        yield connection


def test_reviews_become_decisions_and_the_rest_is_counted_not_exported(review_db, tmp_path):
    result = export_private.export(review_db, tmp_path)
    assert result["kept"] == {"apply": 3, "skip": 3}
    assert result["excluded"] == {"skip/location": 1, "skip/language": 1, "skip/contract": 1,
                                  "skip/salary": 1, "later/-": 1, "no analysis": 1}
    assert result["reviews"] == 12 and result["no_explanation"] == 1          # posting 13 has no match row
    assert sorted(int(path.stem) for path in (tmp_path / "postings").glob("*.fixture")) == [1, 2, 3, 4, 11, 13]
    assert {path.stem for path in (tmp_path / "decisions").glob("*.fixture")} == {"1", "2", "3", "4", "11", "13"}
    assert load(tmp_path / "decisions" / "1.fixture") == {"expected": "apply", "reason": "applied"}
    assert load(tmp_path / "decisions" / "2.fixture") == {"expected": "skip", "reason": "Needs ten years"}
    assert load(tmp_path / "decisions" / "3.fixture") == {"expected": "skip", "reason": "irrelevant"}
    assert load(tmp_path / "decisions" / "11.fixture") == {"expected": "apply", "reason": "Dream role"}


def test_the_real_profile_survives_including_its_first_line(review_db, tmp_path):
    export_private.export(review_db, tmp_path)
    assert (tmp_path / "profile.md").read_text().startswith("<!-- Private evaluation profile")
    assert load_profile(tmp_path) == PROFILE          # the tools drop line one, so nothing real is lost


def test_null_fields_are_exported_as_empty_text(review_db, tmp_path):
    export_private.export(review_db, tmp_path)
    posting = load(tmp_path / "postings" / "11.fixture")
    assert (posting["title"], posting["company"], posting["description"], posting["locations"]) == ("", "", "", [])
    assert job_text(posting) and analysis.job_input(posting)["description"] == ""
    stored = load(tmp_path / "outputs" / "1.fixture")["analysis"]
    assert stored["salary"] == {"min": 50, "max": 60, "currency": "EUR", "period": "year"}
    assert stored["explanation"] == "Explained." and stored["required_languages"] == ["English"]


def snapshot(root):
    return {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_a_changed_dashboard_review_shows_up_after_reexport(review_db, tmp_path):
    export_private.export(review_db, tmp_path)
    review_db.execute("UPDATE reviews SET action='skip', reason='irrelevant', note='Changed my mind' WHERE posting_id=1")
    review_db.execute("UPDATE postings SET title='Renamed' WHERE id=1")
    result = export_private.export(review_db, tmp_path)
    assert load(tmp_path / "decisions" / "1.fixture") == {"expected": "skip", "reason": "Changed my mind"}
    assert load(tmp_path / "postings" / "1.fixture")["title"] == "Renamed"
    assert result["kept"] == {"apply": 2, "skip": 4}


def test_a_review_that_becomes_excluded_loses_all_of_its_files(review_db, tmp_path):
    export_private.export(review_db, tmp_path)
    record_fit.record(lambda job, profile, facts: FitScore(score=50, reasons=[], gaps=[]), "model-x", tmp_path)
    for directory in ("postings", "outputs", "decisions", "fit"):
        assert (tmp_path / directory / "2.fixture").exists()
    review_db.execute("UPDATE reviews SET action='later', reason=NULL WHERE posting_id=2")
    result = export_private.export(review_db, tmp_path)
    assert result["removed"] == 4 and result["kept"] == {"apply": 3, "skip": 2}
    for directory in ("postings", "outputs", "decisions", "fit"):
        assert not (tmp_path / directory / "2.fixture").exists()
        assert (tmp_path / directory / "1.fixture").exists()               # recordings of the others are kept
    assert fit_eval.problems(fit_eval.load_cases(tmp_path)) == []          # and are still current


def test_nothing_exportable_writes_and_deletes_nothing(review_db, tmp_path):
    export_private.export(review_db, tmp_path)
    before = snapshot(tmp_path)
    review_db.execute("DELETE FROM reviews")
    with pytest.raises(ValueError, match="No exportable reviews"):
        export_private.export(review_db, tmp_path)        # e.g. the wrong database must not wipe the export
    assert snapshot(tmp_path) == before


def test_exported_set_runs_through_record_and_evaluate(review_db, tmp_path, capsys):
    export_private.export(review_db, tmp_path)
    record_fit.record(lambda job, profile, facts: FitScore(
        score=90 if job["title"] in ("Job 1", "Job 13", "") else 10, reasons=[], gaps=[]), "model-x", tmp_path)
    assert fit_eval.problems(fit_eval.load_cases(tmp_path)) == []
    assert fit_eval.main([str(tmp_path)]) == 0
    results = (tmp_path / "eval_results.md").read_text()
    assert "6 labelled postings" in results and "Every posting is one you reviewed" in results
    assert "synthetic profile" not in results


def test_export_runs_in_a_read_only_transaction_and_refuses_the_reserved_port(review_db, tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitignore").write_text("private/\n")
    monkeypatch.setattr(export_private, "REPO", repo)
    seen = []
    monkeypatch.setattr(export_private, "connect", lambda: nullcontext(review_db))
    monkeypatch.setattr(export_private, "export", lambda connection, root: seen.append(
        connection.execute("SHOW transaction_read_only").fetchone()[0]) or
        {"reviews": 0, "kept": {}, "excluded": {}, "no_explanation": 0, "removed": 0})
    assert export_private.main([str(repo / "private")]) == 0
    assert seen == ["on"]

    class ReservedPort:
        info = type("Info", (), {"port": 5433})()
        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def execute(self, *args): raise AssertionError("must not run any statement on the reserved port")

    monkeypatch.setattr(export_private, "connect", ReservedPort)
    assert export_private.main([str(repo / "private")]) == 1
    assert "Database port is reserved" in capsys.readouterr().out


def test_private_data_is_only_written_to_gitignored_directories(tmp_path, capsys, monkeypatch):
    export_private.ensure_ignored(export_private.PRIVATE_ROOT)                    # the real default is ignored
    with pytest.raises(ValueError, match="not ignored by git"):
        export_private.ensure_ignored(export_private.REPO / "evals" / "fixtures")   # a tracked directory
    with pytest.raises(ValueError, match="not ignored by git"):
        export_private.ensure_ignored(tmp_path / "elsewhere")                      # outside any repository
    # main() refuses before it opens the database.
    monkeypatch.setattr(export_private, "connect", lambda: pytest.fail("connected before the ignore check"))
    assert export_private.main([str(export_private.REPO / "evals" / "fixtures")]) == 1
    assert "not ignored by git" in capsys.readouterr().out
