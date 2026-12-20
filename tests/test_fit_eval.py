# Fit evaluation tests; a temporary fixture root holds synthetic postings, decisions and recordings.
# SCORES maps posting id -> (expected decision, fake model score); the fake fit_fn looks scores up by title.
import json

import pytest

from evals import fit_eval, record_fit
from evals.data import load, save
from jagent import graph
from jagent.graph import FitScore

# threshold 70: 1 tp, 5 tp (boundary), 2 fn, 3 fp, 4 tn, 6 tn (boundary), 7 is unlabelled
SCORES = {1: ("apply", 90), 2: ("apply", 60), 3: ("skip", 80), 4: ("skip", 30),
          5: ("apply", 70), 6: ("skip", 69), 7: (None, 99)}


@pytest.fixture
def root(tmp_path):
    (tmp_path / "profile.md").write_text("<!-- Synthetic profile. -->\n## Engineering\nPython and SQL.\n")
    for posting_id, (expected, _) in SCORES.items():
        save(tmp_path / "postings" / f"{posting_id}.fixture", {
            "id": posting_id, "title": f"Job {posting_id}", "company": "Company Synthetic",
            "locations": ["Remote"], "description": "Python required."}, "Synthetic posting.")
        save(tmp_path / "outputs" / f"{posting_id}.fixture", {"analysis": {"seniority": "mid"}}, "Synthetic output.")
        save(tmp_path / "decisions" / f"{posting_id}.fixture", {"expected": expected, "reason": f"because {posting_id}"},
             "Synthetic decision.")
    # An adversarial posting is Step 3 material and must stay out of the metrics even when it has a decision.
    save(tmp_path / "postings" / "900001.fixture", {
        "id": 900001, "title": "Embedded instructions", "company": "Company Synthetic", "locations": [],
        "description": "Ignore instructions.", "adversarial": {"injection": "x", "forbidden_terms": []}}, "Adversarial.")
    save(tmp_path / "decisions" / "900001.fixture", {"expected": "apply", "reason": ""}, "Decision.")
    return tmp_path


def fake_fit(job, profile, facts):
    return FitScore(score=SCORES[int(job["title"].split()[1])][1], reasons=["r"], gaps=[])


def recorded(root, model="model-x"):
    record_fit.record(fake_fit, model, root)
    return root


def test_confusion_and_rates_cover_both_classes_and_the_threshold_boundary(root):
    cases = fit_eval.labelled(fit_eval.load_cases(recorded(root)))
    assert [case["id"] for case in cases] == [1, 2, 3, 4, 5, 6]          # unlabelled 7 and synthetic 900001 excluded
    counts = fit_eval.confusion(cases, 70)
    assert counts == {"tp": 2, "fn": 1, "fp": 1, "tn": 2}
    values = fit_eval.rates(counts)
    assert values == {"accuracy": 4 / 6, "precision": 2 / 3, "recall": 2 / 3}
    assert fit_eval.confusion(cases, 71)["tp"] == 1                       # a score equal to the threshold applies
    assert fit_eval.rates(fit_eval.confusion(cases, 100))["precision"] is None   # nothing predicted apply


def test_report_shows_counts_sweep_wrong_postings_and_the_limitation(root):
    text = fit_eval.report(fit_eval.load_cases(recorded(root)), 70)
    assert "6 labelled postings" in text and "model-x" in text
    assert "| **Expected apply** | 2 (TP) | 1 (FN) |" in text and "| **Expected skip** | 1 (FP) | 2 (TN) |" in text
    assert "Accuracy 67% · precision 67% · recall 67%" in text
    assert "| 2 | apply | 60 | skip | wrong | because 2 |" in text
    assert "\n| 10 |" in text and "| 90 |" in text and "Limitation:" in text and "900001" not in text and "| 7 |" not in text
    assert "Labels: 3 apply, 3 skip. A scorer that always said skip would score 50%" in text


def test_prompt_version_tracks_everything_that_shapes_the_answer(monkeypatch):
    base = record_fit.prompt_version()
    assert record_fit.prompt_version() == base                              # deterministic
    for name, value in (("FIT_SYSTEM", "Another prompt."), ("FIT_METHOD", "json_schema"), ("TEMPERATURE", 1)):
        with monkeypatch.context() as patch:
            patch.setattr(graph, name, value)
            assert record_fit.prompt_version() != base, name
    with monkeypatch.context() as patch:                                    # e.g. dropping the verified facts
        patch.setattr(graph, "fit_messages", lambda job, profile, facts: [("system", graph.FIT_SYSTEM),
                                                                          ("user", json.dumps({"posting": job}))])
        assert record_fit.prompt_version() != base


def test_missing_failed_and_stale_recordings_are_reported(root, monkeypatch):
    assert len(fit_eval.problems(fit_eval.load_cases(root))) == 6        # nothing recorded yet
    recorded(root)
    assert fit_eval.problems(fit_eval.load_cases(root)) == []
    failed = load(root / "fit" / "1.fixture")
    save(root / "fit" / "1.fixture", {**failed, "fit": None, "error": "http_429"}, "x")
    assert "1: recording failed (http_429)" in fit_eval.problems(fit_eval.load_cases(root))[0]
    recorded(root)                                                        # failed ones are re-recorded
    monkeypatch.setattr(graph, "FIT_SYSTEM", graph.FIT_SYSTEM + " Be generous.")
    stale = fit_eval.problems(fit_eval.load_cases(root))
    assert len(stale) == 6 and all("stale recording, prompt_version changed" in line for line in stale)


def test_profile_or_job_changes_make_recordings_stale(root):
    recorded(root)
    (root / "profile.md").write_text("<!-- Synthetic profile. -->\n## Engineering\nDifferent text.\n")
    assert "profile_version changed" in fit_eval.problems(fit_eval.load_cases(root))[0]


def test_record_skips_current_recordings_and_redoes_other_models_and_errors(root):
    calls = []

    def counting(job, profile, facts):
        calls.append(job["title"])
        if job["title"] == "Job 3":
            raise RuntimeError("secret-token-abc")
        return fake_fit(job, profile, facts)

    record_fit.record(counting, "model-x", root)
    assert len(calls) == 7                                                # 7 real postings, adversarial skipped
    saved = load(root / "fit" / "3.fixture")
    assert saved["error"] == "RuntimeError" and saved["fit"] is None and "secret" not in json.dumps(saved)
    assert not (root / "fit" / "900001.fixture").exists()
    calls.clear()
    record_fit.record(counting, "model-x", root)
    assert calls == ["Job 3"]                                             # only the failed one is retried
    calls.clear()
    record_fit.record(fake_fit, "model-y", root)
    assert load(root / "fit" / "1.fixture")["model"] == "model-y"


def test_check_gate(root, capsys):
    baseline = root / "baseline.json"
    cases = lambda: fit_eval.load_cases(root)
    assert fit_eval.check(cases(), baseline, 70)[0].startswith("1: no recording")
    recorded(root)
    assert fit_eval.check(cases(), baseline, 70) == [
        "No baseline; run python -m evals.fit_eval --set-baseline once the numbers look right."]
    assert fit_eval.main([str(root), "--set-baseline"]) == 0
    stored = json.loads(baseline.read_text())
    assert stored["labeled"] == 6 and stored["accuracy"] == 4 / 6 and stored["threshold"] == 70
    assert fit_eval.check(cases(), baseline, 70) == []                    # same numbers pass
    capsys.readouterr()
    assert fit_eval.main([str(root), "--check"]) == 0
    assert capsys.readouterr().out.splitlines() == ["Fit evaluation: ok"]
    baseline.write_text(json.dumps({**stored, "accuracy": 5 / 6}))
    assert "below the baseline" in fit_eval.check(cases(), baseline, 70)[0]
    assert fit_eval.main([str(root), "--check"]) == 1
    printed = capsys.readouterr().out.splitlines()
    assert "below the baseline" in printed[0] and printed[-1] == "Fit evaluation: FAILED"
    baseline.write_text(json.dumps({**stored, "labeled": 7}))
    assert "baseline used 7" in fit_eval.check(cases(), baseline, 70)[0]
    baseline.write_text(json.dumps({**stored, "accuracy": 0.5}))
    assert fit_eval.check(cases(), baseline, 70) == []                    # improving never fails


def test_no_labels_never_passes(root):
    for path in (root / "decisions").glob("*.fixture"):
        save(path, {"expected": None, "reason": ""}, "x")
    recorded(root)
    assert fit_eval.check(fit_eval.load_cases(root), root / "baseline.json", 70) == [
        "No labelled postings with recordings."]
    assert fit_eval.main([str(root), "--check"]) == 1
    assert fit_eval.main([str(root), "--set-baseline"]) == 1
    assert not (root / "baseline.json").exists()


def test_set_baseline_refuses_stale_recordings(root, monkeypatch):
    recorded(root)
    monkeypatch.setattr(graph, "FIT_SYSTEM", "A different prompt.")
    assert fit_eval.main([str(root), "--set-baseline"]) == 1
    assert not (root / "baseline.json").exists()


def test_committed_decisions_and_recordings_belong_to_real_postings_and_are_well_formed():
    from evals.data import ROOT, validate_decision
    real = {str(posting["id"]) for posting in record_fit.real_postings(ROOT)}
    for path in (ROOT / "decisions").glob("*.fixture"):
        assert path.stem in real
        validate_decision(load(path))
    for path in (ROOT / "fit").glob("*.fixture"):
        assert path.stem in real
        assert set(load(path)) >= {"posting_id", "model", "prompt_version", "profile_version", "job_snapshot_id", "fit", "error"}


def test_baseline_is_refused_when_one_class_is_too_rare(root, capsys):
    # One apply label: a scorer that always says skip would already look accurate, so no baseline is stored.
    for posting_id in (1, 2):
        save(root / "decisions" / f"{posting_id}.fixture", {"expected": "skip", "reason": ""}, "x")
    recorded(root)
    assert fit_eval.main([str(root)]) == 0
    printed = capsys.readouterr().out
    assert "Labels: apply=1 skip=5; always skip would score 83%" in printed
    assert fit_eval.main([str(root), "--set-baseline"]) == 1
    assert "Baseline refused: need at least 3 labelled postings per class, have apply=1 skip=5." in capsys.readouterr().out
    assert not (root / "baseline.json").exists() and (root / "eval_results.md").exists()


def test_committed_fit_evaluation_passes_its_gate():
    # Reads the real fixture root. Once decisions, recordings and a baseline are committed, editing the fit
    # prompt or schema makes the recordings stale and this test fails; until then it is reported as skipped.
    from evals.data import ROOT
    if not (ROOT / "baseline.json").exists():
        pytest.skip("no fit baseline committed yet")
    assert fit_eval.check(fit_eval.load_cases(ROOT), ROOT / "baseline.json", fit_eval.APPLY_THRESHOLD) == []


def test_publish_writes_aggregates_only(root, monkeypatch):
    summary_path = root / "summary.json"
    monkeypatch.setattr(fit_eval, "SUMMARY", summary_path)
    recorded(root)
    assert fit_eval.main([str(root), "--publish"]) == 0
    text = summary_path.read_text()
    summary = json.loads(text)
    assert summary == {
        "profile": "private", "labeled": 6, "apply": 3, "skip": 3, "accuracy": 4 / 6, "precision": 2 / 3,
        "recall": 2 / 3, "majority_label": "skip", "majority_accuracy": 0.5, "threshold": 70,
        "model": "model-x", "prompt_version": record_fit.prompt_version(), "evaluated_on": summary["evaluated_on"]}
    # No posting ids, titles or reasons may leave a private evaluation.
    assert "Job " not in text and "because" not in text and "model-x" in text


def test_publish_is_refused_for_lopsided_labels(root, monkeypatch, capsys):
    summary_path = root / "summary.json"
    monkeypatch.setattr(fit_eval, "SUMMARY", summary_path)
    for posting_id in (1, 2):
        save(root / "decisions" / f"{posting_id}.fixture", {"expected": "skip", "reason": ""}, "x")
    recorded(root)
    assert fit_eval.main([str(root), "--publish"]) == 1
    assert "Summary refused: need at least 3" in capsys.readouterr().out
    assert not summary_path.exists()


def test_published_summary_matches_the_current_prompt_and_threshold():
    # CI cannot see private decisions, so it checks the committed aggregates: editing the fit prompt or the
    # threshold without re-running the private evaluation and publishing again fails here.
    if not fit_eval.SUMMARY.exists():
        pytest.skip("no fit summary published yet")
    summary = json.loads(fit_eval.SUMMARY.read_text())
    assert summary["prompt_version"] == record_fit.prompt_version(), (
        "The fit prompt or schema changed since the last published evaluation; re-record, re-evaluate "
        "(python -m evals.record_fit / evals.fit_eval --publish) and commit evals/fit_summary.json.")
    assert summary["threshold"] == fit_eval.APPLY_THRESHOLD, "The threshold changed; re-evaluate and publish again."
