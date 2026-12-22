# Remotive adapter; API_URL requests software jobs and publication dates use UTC.
import httpx

from jagent.models import Posting, utc_datetime

API_URL = "https://remotive.com/api/remote-jobs?category=software-dev"


def parse_response(data: dict) -> list[Posting]:
    postings = []
    for item in data["jobs"]:
        location = item.get("candidate_required_location", "").strip()
        postings.append(Posting(
            source="remotive", source_id=str(item["id"]), url=item["url"],
            company=item["company_name"].strip(), title=item["title"],
            locations=[location] if location else [], remote=True,
            posted_at=utc_datetime(item["publication_date"]), description=item["description"],
        ))
    return postings


def fetch() -> list[Posting]:
    # The API's default limit is all matching jobs; there are no pages to follow.
    response = httpx.get(API_URL, timeout=30, follow_redirects=True)
    response.raise_for_status()
    return parse_response(response.json())
