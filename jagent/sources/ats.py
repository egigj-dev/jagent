# ATS adapters; PLATFORM_URLS maps public board APIs and slug identifies each company board.
from datetime import UTC, datetime
import re

import httpx

from jagent import models
from jagent.models import Posting

PLATFORM_URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
    "lever": "https://api.lever.co/v0/postings/{slug}",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{slug}",
    "smartrecruiters": "https://api.smartrecruiters.com/v1/companies/{slug}/postings",
}


def utc_datetime(value):
    # Lever sends milliseconds since the epoch; the other boards send ISO 8601 text.
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value / 1000, UTC)
    return models.utc_datetime(value)


def locations(value):
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, dict):
        return [str(item) for item in value.values() if item]
    return []


def parse_greenhouse(data, slug):
    return [
        Posting(
            source=f"ats:greenhouse:{slug}", source_id=str(job["id"]),
            url=job.get("absolute_url"), company=slug, title=job["title"],
            locations=locations(job.get("location")), description=job.get("content"),
            # updated_at changes with every edit, which would make old jobs look new.
            posted_at=utc_datetime(job.get("first_published") or job.get("updated_at")),
        )
        for job in data.get("jobs", [])
    ]


def lever_description(job):
    # Lever keeps sections such as the requirements in lists, outside the main description.
    sections = [f"<h3>{section.get('text') or ''}</h3>\n{section.get('content') or ''}"
                for section in job.get("lists") or []]
    main = job.get("descriptionPlain") or job.get("description")
    return "\n".join(part for part in [main, *sections] if part) or None


def parse_lever(data, slug):
    return [
        Posting(
            source=f"ats:lever:{slug}", source_id=job["id"],
            url=job.get("hostedUrl") or job.get("applyUrl"), company=slug,
            title=job["text"], locations=locations(job.get("categories", {}).get("location")),
            description=lever_description(job),
            posted_at=utc_datetime(job.get("createdAt")),
        )
        for job in data
    ]


def parse_ashby(data, slug):
    return [
        Posting(
            source=f"ats:ashby:{slug}", source_id=job["id"],
            url=job.get("jobUrl") or job.get("applyUrl"), company=slug,
            title=job["title"], locations=locations(job.get("location")),
            description=job.get("descriptionHtml") or job.get("descriptionPlain"),
            posted_at=utc_datetime(job.get("publishedAt")),
        )
        for job in data.get("jobs", [])
    ]


def parse_smartrecruiters(data, slug):
    return [
        Posting(
            source=f"ats:smartrecruiters:{slug}", source_id=job["id"],
            url=job.get("ref") or f"https://jobs.smartrecruiters.com/{slug}/{job['id']}",
            company=slug, title=job["name"], locations=locations(job.get("location")),
            description=job.get("jobAd", {}).get("sections", {}).get("jobDescription", {}).get("text"),
            posted_at=utc_datetime(job.get("releasedDate")),
        )
        for job in data.get("content", [])
    ]


PARSERS = {
    "greenhouse": parse_greenhouse,
    "lever": parse_lever,
    "ashby": parse_ashby,
    "smartrecruiters": parse_smartrecruiters,
}


def fetch(platform, slug):
    if platform not in PLATFORM_URLS:
        raise ValueError(f"Unknown ATS platform: {platform}")
    params = {"content": "true"} if platform == "greenhouse" else {}
    if platform == "smartrecruiters":
        params = {"limit": 100}
    response = httpx.get(
        PLATFORM_URLS[platform].format(slug=slug), params=params,
        timeout=30, follow_redirects=True,
    )
    response.raise_for_status()
    return PARSERS[platform](response.json(), slug)


BOARD_PATTERNS = {
    "greenhouse": re.compile(
        r"(?:boards|job-boards)\.greenhouse\.io/([a-z0-9_-]+)", re.IGNORECASE,
    ),
    "lever": re.compile(r"jobs\.lever\.co/([a-z0-9_-]+)", re.IGNORECASE),
    "ashby": re.compile(r"jobs\.ashbyhq\.com/([a-z0-9_-]+)", re.IGNORECASE),
    "smartrecruiters": re.compile(
        r"jobs\.smartrecruiters\.com/([a-z0-9_-]+)", re.IGNORECASE,
    ),
}


def extract_company_slugs(text):
    found = set()
    for platform, pattern in BOARD_PATTERNS.items():
        for match in pattern.finditer(text or ""):
            found.add((platform, match.group(1).lower()))
    return found
