# Record one fit-score call per real posting into fit/; this is the only eval script besides record.py
# and run_graph.py that calls a model. A recording stores the prompt, profile and job versions it was made
# with, so evals.fit_eval can tell when it is stale. Usage: uv run python -m evals.record_fit [root]
import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
import time

from evals.data import ROOT, job_text, load, save
from jagent import analysis, graph
from jagent.briefing.evidence import text_version
from jagent.graph import chat_model, fit_and_draft


def prompt_version():
    # Covers everything that shapes the answer: the messages sent for a fixed sample input, the output
    # schema, the structured-output method and the temperature. A change to any of them needs a new recording.
    sample = graph.fit_messages({"title": "T", "company": "C", "locations": ["L"], "description": "D"},
                                "P", {"seniority": "mid"})
    return text_version(json.dumps([sample, graph.FitScore.model_json_schema(), graph.FIT_METHOD,
                                    graph.TEMPERATURE], sort_keys=True))


def real_postings(root=ROOT):
    postings = [load(path) for path in sorted((root / "postings").glob("*.fixture"))]
    return [posting for posting in postings if not posting.get("adversarial")]


def load_profile(root=ROOT):
    return (root / "profile.md").read_text().split("\n", 1)[1]


def versions(posting, profile):
    return {"prompt_version": prompt_version(), "profile_version": text_version(profile),
            "job_snapshot_id": text_version(job_text(posting))}


def record(fit_fn, model, root=ROOT, pause=0):
    # fit_fn(job, profile, facts) -> FitScore; model names the model for the stored record.
    profile = load_profile(root)
    first = True
    for posting in real_postings(root):
        target = root / "fit" / f"{posting['id']}.fixture"
        current = versions(posting, profile)
        if target.exists():
            previous = load(target)
            if not previous["error"] and previous["model"] == model and all(
                    previous[key] == value for key, value in current.items()):
                print(f"Already recorded: {posting['id']}", flush=True)
                continue
        if not first:
            time.sleep(pause)
        first = False
        facts = (load(root / "outputs" / f"{posting['id']}.fixture")).get("analysis")
        result = {"posting_id": posting["id"], "model": model, **current,
                  "recorded_at": datetime.now(UTC).isoformat(), "fit": None, "error": None}
        started = time.perf_counter()
        try:
            if facts is None:
                raise ValueError("No recorded analysis for this posting")
            result["fit"] = fit_fn(analysis.job_input(posting), profile, facts).model_dump()
        except Exception as error:
            # Provider exceptions may contain secrets, so record only the error type.
            result["error"] = analysis.error_type(error)
        result["latency_seconds"] = round(time.perf_counter() - started, 6)
        save(target, result, "Recorded fit score; versions identify the prompt, profile and job it was made with.")
        score = result["fit"]["score"] if result["fit"] else None
        print(f"Recorded {posting['id']}: score={score} error={result['error']}", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="record_fit")
    parser.add_argument("root", nargs="?", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    try:
        settings = analysis.llm_settings()
    except ValueError as error:
        print(str(error))
        return 1
    fit_fn, _ = fit_and_draft(chat_model(settings))
    record(fit_fn, settings["LLM_MODEL"], args.root, analysis.REQUEST_PAUSE_SECONDS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
