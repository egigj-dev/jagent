# Run the posting graph over the frozen eval postings; rows holds one outcome per posting.
# Usage: uv run python -m evals.run_graph   (needs LLM_BASE_URL, LLM_API_KEY and LLM_MODEL, like jagent analyze)
import json
from pathlib import Path
import time

from jagent import analysis
from jagent.graph import analyze_job, build_graph, chat_model, fit_and_draft, parse_salary_expectation

from evals.data import ROOT, load


FILTERS_PATH = Path(__file__).resolve().parent.parent / "filters.json"


def load_postings(root=ROOT):
    return [load(path) for path in sorted((root / "postings").glob("*.fixture"))]


def load_profile(root=ROOT):
    return (root / "profile.md").read_text().split("\n", 1)[1]


def run_all(app, postings, profile, pause=0):
    # pause: seconds to wait between postings so a live run stays under provider rate limits.
    rows = []
    for posting in postings:
        if rows:
            time.sleep(pause)
        row = {"id": posting["id"], "title": posting["title"], "score": None,
               "route": None, "salary_ok": None, "error": None}
        try:
            # One thread per posting; this runner never resumes, so drafts stay paused for approval.
            state = app.invoke({"posting": analysis.job_input(posting), "profile": profile},
                               {"configurable": {"thread_id": str(posting["id"])}})
            row.update(score=state["fit"]["score"], salary_ok=state["salary_ok"],
                       route="awaiting approval" if "__interrupt__" in state else "below threshold")
        except Exception as error:
            # Provider exceptions may contain secrets, so record only the error type.
            row["error"] = analysis.error_type(error)
        rows.append(row)
    return rows


def main():
    try:
        settings = analysis.llm_settings()
        expectation = (parse_salary_expectation(json.loads(FILTERS_PATH.read_text()))
                       if FILTERS_PATH.exists() else None)
    except ValueError as error:
        print(str(error))
        return 1
    if expectation is None:
        print("No salary_expectation in filters.json; salary_ok will be None.")
    fit_fn, draft_fn = fit_and_draft(chat_model(settings))
    app = build_graph(lambda job, profile: analyze_job(job, profile, settings), fit_fn, draft_fn,
                      salary_expectation=expectation)
    rows = run_all(app, load_postings(), load_profile(), analysis.REQUEST_PAUSE_SECONDS)
    for row in rows:
        print(f"{row['id']:>7}  score={row['score']}  route={row['route']}  "
              f"salary_ok={row['salary_ok']}  error={row['error']}  {row['title'][:40]}")
    failed = sum(bool(row["error"]) for row in rows)
    print(f"Processed={len(rows) - failed} failed={failed} awaiting_approval={sum(row['route'] == 'awaiting approval' for row in rows)}")
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
