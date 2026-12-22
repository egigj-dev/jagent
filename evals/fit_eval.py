# Offline fit evaluation from human decisions plus recorded scores; "apply" is the positive class.
# cases pair each real posting with its decision and recording; counts is the apply confusion matrix
# (tp, fp, fn, tn); baseline.json in the fixture root stores the accuracy a change must not drop below;
# fit_summary.json holds aggregates only, so it is safe to commit even when the data is private.
# Usage: uv run python -m evals.fit_eval [root] [--check | --set-baseline | --publish]
import argparse
from datetime import UTC, datetime
import json
from pathlib import Path

from evals.data import ROOT, load, load_decision, load_profile
from evals.record_fit import prompt_version, real_postings, versions
from jagent.graph import APPLY_THRESHOLD

SWEEP = tuple(range(10, 100, 10))   # thresholds to report; scores can sit well below the default
MIN_PER_CLASS = 3   # a baseline needs at least this many apply and this many skip labels
SUMMARY = Path(__file__).with_name("fit_summary.json")
LIMITATION = ("Every frozen posting was already in the top 3% of embedding matches, so this measures "
              "fit only among strong shortlist candidates, and decisions judge the synthetic profile.")
PRIVATE_LIMITATION = ("Every posting is one you reviewed in the dashboard, so this measures fit among "
                      "shortlisted postings only. Decisions were made with the analysis explanation visible, "
                      "possibly under an earlier profile version, while the scorer sees the current profile.")


def load_cases(root):
    profile = load_profile(root)
    cases = []
    for posting in real_postings(root):
        path = root / "fit" / f"{posting['id']}.fixture"
        decision = load_decision(root, posting["id"])
        cases.append({"id": posting["id"], "title": posting["title"], **decision,
                      "recording": load(path) if path.exists() else None,
                      "current": versions(posting, profile)})
    return cases


def problems(cases):
    # Only labelled postings matter; each needs a usable recording made with the current prompt and inputs.
    found = []
    for case in cases:
        if not case["expected"]:
            continue
        recording = case["recording"]
        if recording is None:
            found.append(f"{case['id']}: no recording; run python -m evals.record_fit")
        elif recording["error"] or not recording["fit"]:
            found.append(f"{case['id']}: recording failed ({recording['error']}); run python -m evals.record_fit")
        elif any(recording[key] != value for key, value in case["current"].items()):
            changed = [key for key, value in case["current"].items() if recording[key] != value]
            found.append(f"{case['id']}: stale recording, {', '.join(changed)} changed; "
                         "run python -m evals.record_fit")
    return found


def labelled(cases):
    return [case for case in cases if case["expected"] and case["recording"] and case["recording"]["fit"]]


def confusion(cases, threshold):
    counts = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
    for case in cases:
        predicted = case["recording"]["fit"]["score"] >= threshold
        counts[("t" if predicted == (case["expected"] == "apply") else "f") + ("p" if predicted else "n")] += 1
    return counts


def rates(counts):
    total = sum(counts.values())
    return {"accuracy": (counts["tp"] + counts["tn"]) / total if total else None,
            "precision": counts["tp"] / (counts["tp"] + counts["fp"]) if counts["tp"] + counts["fp"] else None,
            "recall": counts["tp"] / (counts["tp"] + counts["fn"]) if counts["tp"] + counts["fn"] else None}


def majority(cases):
    # Accuracy of a scorer that always predicts the more common label, and which label that is.
    counts = {label: sum(case["expected"] == label for case in cases) for label in ("apply", "skip")}
    label = "apply" if counts["apply"] > counts["skip"] else "skip"
    return counts, label, counts[label] / len(cases)


def percent(value):
    return "n/a" if value is None else f"{value:.0%}"


def report(cases, threshold, limitation=LIMITATION):
    used = labelled(cases)
    counts = confusion(used, threshold)
    values = rates(counts)
    models = sorted({case["recording"]["model"] for case in used})
    class_totals, always, always_accuracy = majority(used) if used else ({}, "skip", None)
    lines = [
        "# Fit evaluation", "",
        f"Model: {', '.join(models)} · prompt version {prompt_version()} · threshold {threshold} · "
        f"{len(used)} labelled postings", "",
        f"Accuracy {percent(values['accuracy'])} · precision {percent(values['precision'])} · "
        f"recall {percent(values['recall'])}. One posting moves accuracy by {percent(1 / len(used)) if used else 'n/a'}.", "",
        f"Labels: {class_totals.get('apply')} apply, {class_totals.get('skip')} skip. A scorer that always said "
        f"{always} would score {percent(always_accuracy)}, so accuracy only means something above that.", "",
        "| | Predicted apply | Predicted skip |", "|---|---|---|",
        f"| **Expected apply** | {counts['tp']} (TP) | {counts['fn']} (FN) |",
        f"| **Expected skip** | {counts['fp']} (FP) | {counts['tn']} (TN) |", "",
        "## Threshold sweep", "", "| Threshold | Accuracy | Precision | Recall |", "|---|---|---|---|"]
    for candidate in SWEEP:
        swept = rates(confusion(used, candidate))
        lines.append(f"| {candidate} | {percent(swept['accuracy'])} | {percent(swept['precision'])} | "
                     f"{percent(swept['recall'])} |")
    lines += ["", "## Postings", "", "| Posting | Expected | Score | Predicted | Result | Reason |", "|---|---|---|---|---|---|"]
    for case in used:
        score = case["recording"]["fit"]["score"]
        predicted = "apply" if score >= threshold else "skip"
        lines.append(f"| {case['id']} | {case['expected']} | {score} | {predicted} | "
                     f"{'ok' if predicted == case['expected'] else 'wrong'} | {case['reason'] or ''} |")
    return "\n".join([*lines, "", f"Limitation: {limitation}", ""])


def check(cases, baseline_path, threshold):
    found = problems(cases)
    used = labelled(cases)
    if not used:
        return found + ["No labelled postings with recordings."]
    if not baseline_path.exists():
        return found + ["No baseline; run python -m evals.fit_eval --set-baseline once the numbers look right."]
    baseline = json.loads(baseline_path.read_text())
    accuracy = rates(confusion(used, threshold))["accuracy"]
    if len(used) < baseline["labeled"]:
        found.append(f"Only {len(used)} labelled postings; the baseline used {baseline['labeled']}.")
    if accuracy < baseline["accuracy"]:
        found.append(f"Accuracy {accuracy:.3f} is below the baseline {baseline['accuracy']:.3f}.")
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(prog="fit_eval")
    parser.add_argument("root", nargs="?", type=Path, default=ROOT)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Exit 1 on stale recordings or a drop below the baseline")
    mode.add_argument("--set-baseline", action="store_true", help="Store the current accuracy as the baseline")
    mode.add_argument("--publish", action="store_true",
                      help="Write evals/fit_summary.json: aggregates only, so CI can see private results")
    args = parser.parse_args(argv)
    cases = load_cases(args.root)
    baseline_path = args.root / "baseline.json"
    # Results live beside the data, so the fixture privacy audit also covers them.
    results_path = args.root / "eval_results.md"
    if args.check:
        failures = check(cases, baseline_path, APPLY_THRESHOLD)
        for failure in failures:
            print(failure)
        print("Fit evaluation: " + ("FAILED" if failures else "ok"))
        return int(bool(failures))
    failures = problems(cases)
    used = labelled(cases)
    if failures or not used:
        for failure in failures or ["No labelled postings with recordings."]:
            print(failure)
        return 1
    results_path.write_text(report(cases, APPLY_THRESHOLD, LIMITATION if args.root == ROOT else PRIVATE_LIMITATION))
    values = rates(confusion(used, APPLY_THRESHOLD))
    totals, always, always_accuracy = majority(used)
    print(f"Accuracy {percent(values['accuracy'])} precision {percent(values['precision'])} "
          f"recall {percent(values['recall'])} over {len(used)} postings; wrote {results_path}")
    print(f"Labels: apply={totals['apply']} skip={totals['skip']}; always {always} would score {percent(always_accuracy)}")
    if (args.set_baseline or args.publish) and min(totals.values()) < MIN_PER_CLASS:
        print(f"{'Baseline' if args.set_baseline else 'Summary'} refused: need at least {MIN_PER_CLASS} "
              f"labelled postings per class, have apply={totals['apply']} skip={totals['skip']}.")
        return 1
    if args.publish:
        SUMMARY.write_text(json.dumps({
            "profile": "synthetic" if args.root == ROOT else "private", "labeled": len(used),
            "apply": totals["apply"], "skip": totals["skip"], **values,
            "majority_label": always, "majority_accuracy": always_accuracy, "threshold": APPLY_THRESHOLD,
            "model": ", ".join(sorted({case["recording"]["model"] for case in used})),
            "prompt_version": prompt_version(), "evaluated_on": datetime.now(UTC).date().isoformat()},
            indent=2) + "\n")
        print(f"Summary written to {SUMMARY}")
    if args.set_baseline:
        baseline_path.write_text(json.dumps({"accuracy": values["accuracy"], "labeled": len(used),
                                             "threshold": APPLY_THRESHOLD, "prompt_version": prompt_version()},
                                            indent=2) + "\n")
        print(f"Baseline written to {baseline_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
