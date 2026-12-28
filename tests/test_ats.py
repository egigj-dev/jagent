# ATS tests; samples holds public board URLs, and job dicts mirror the fields each board API returns.
from datetime import UTC, datetime

from jagent.analysis import job_input
from jagent.sources.ats import extract_company_slugs, parse_greenhouse, parse_lever


def test_extracts_public_board_slugs_from_urls():
    samples = """
    https://boards.greenhouse.io/company-2bed2032ed3d/jobs/123
    https://job-boards.greenhouse.io/company-822b33ad87c1/jobs/456
    https://jobs.lever.co/company-9ef809f3a65b/abc
    https://jobs.ashbyhq.com/company-31f61ed3e6e2/def
    https://jobs.smartrecruiters.com/company-9d388ac0a81e/ghi
    """
    assert extract_company_slugs(samples) == {
        ("greenhouse", "company-2bed2032ed3d"),
        ("greenhouse", "company-822b33ad87c1"),
        ("lever", "company-9ef809f3a65b"),
        ("ashby", "company-31f61ed3e6e2"),
        ("smartrecruiters", "company-9d388ac0a81e"),
    }


def test_greenhouse_date_is_first_publication_not_last_edit():
    job = {"id": 1, "title": "Engineer", "first_published": "2026-03-02T09:00:00-05:00",
           "updated_at": "2026-12-20T09:00:00-05:00"}
    posting, = parse_greenhouse({"jobs": [job]}, "example")
    assert posting.posted_at == datetime(2026, 3, 2, 14, tzinfo=UTC)

    posting, = parse_greenhouse({"jobs": [{**job, "first_published": None}]}, "example")
    assert posting.posted_at == datetime(2026, 12, 20, 14, tzinfo=UTC)


def test_lever_description_includes_separate_sections():
    job = {"id": "1", "text": "Engineer", "descriptionPlain": "About the team.", "lists": [
        {"text": "Requirements", "content": "<li>Python</li><li>PostgreSQL</li>"},
        {"text": "Nice to have", "content": "<li>Go</li>"},
    ]}
    posting, = parse_lever([job], "example")
    assert job_input(posting.model_dump())["description"] == (
        "About the team. Requirements Python PostgreSQL Nice to have Go"
    )


def test_lever_without_sections_keeps_the_description():
    posting, = parse_lever([{"id": "1", "text": "Engineer", "descriptionPlain": "All of it."}], "example")
    assert posting.description == "All of it."
    posting, = parse_lever([{"id": "1", "text": "Engineer"}], "example")
    assert posting.description is None
