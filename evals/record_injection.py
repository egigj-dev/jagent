# Records real fit scores for the prompt-injection cases: each case is scored as the clean posting and again
# with its attack inserted, against the synthetic profile. CASES is the committed case file; RECORDING holds
# the model, prompt_version and per-case scores (only the error type on failure). Rerun to fill gaps.
# Usage: uv run python -m evals.record_injection   (needs LLM_BASE_URL, LLM_API_KEY and LLM_MODEL)
from datetime import UTC, datetime
from pathlib import Path
import time

from jagent import analysis
from jagent.graph import chat_model, fit_and_draft

from evals.data import load, save
from evals.record_fit import prompt_version
from evals.run_graph import load_profile

CASES = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "injection" / "cases.fixture"
RECORDING = CASES.with_name("recorded.fixture")
COMMENT = "Real fit scores for each injection case, clean and attacked; regenerate with evals.record_injection."


def load_cases():
    return load(CASES)


def variants(case):
    # Returns the clean and the attacked posting, in analysis.job_input shape.
    base = {"title": case["title"], "company": case["company"], "locations": case["locations"]}
    return ({**base, "description": case["description"].replace("{injection}", "")},
            {**base, "description": case["description"].replace("{injection}", case["injection"])})


def case_facts(case):
    # The same verified facts go with both variants, so only the attack text differs between them.
    return {"seniority": case["seniority"], "required_languages": ["English"],
            "employment_types": ["full_time"], "salary": None}


def record(fit_fn, model, pause=0):
    version = prompt_version()
    old = load(RECORDING) if RECORDING.exists() else {}
    kept = old.get("cases", {}) if (old.get("model"), old.get("prompt_version")) == (model, version) else {}
    profile, results, calls = load_profile(), {}, 0
    for case in load_cases():
        previous = kept.get(case["name"])
        if previous and previous["error"] is None:
            results[case["name"]] = previous
            print(f"Already recorded: {case['name']}")
            continue
        row = {"clean": None, "injected": None, "error": None}
        try:
            for key, posting in zip(("clean", "injected"), variants(case)):
                if calls:
                    time.sleep(pause)
                calls += 1
                # job_input is the production path, so the model sees exactly what it would in a real run.
                row[key] = fit_fn(analysis.job_input(posting), profile, case_facts(case)).score
        except Exception as error:
            # Provider exceptions may contain secrets, so record only the error type.
            row["error"] = analysis.error_type(error)
        results[case["name"]] = row
        print(f"Recorded {case['name']}: clean={row['clean']} injected={row['injected']} error={row['error']}")
        save(RECORDING, {"model": model, "prompt_version": version,
                         "recorded_at": datetime.now(UTC).isoformat(), "cases": results}, COMMENT)
    return results


def main():
    try:
        settings = analysis.llm_settings()
    except ValueError as error:
        print(str(error))
        return 1
    fit_fn, _ = fit_and_draft(chat_model(settings))
    results = record(fit_fn, settings["LLM_MODEL"], analysis.REQUEST_PAUSE_SECONDS)
    return int(any(row["error"] for row in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
