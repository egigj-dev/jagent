# Export a private evaluation set from the database into a gitignored root: the real profile, every posting
# you reviewed in the dashboard with its stored analysis, and your decision as the label. Read-only on the
# database. FIT_SKIP_REASONS are the skip reasons that judge fit; location, language, contract and salary
# skips are rule decisions and "later" is undecided, so those reviews are counted but not exported.
# Usage: uv run python -m evals.export_private [root]    (root defaults to evals/private)
import argparse
from collections import Counter
from pathlib import Path
import subprocess

from psycopg.rows import dict_row

from evals.data import DECISION_COMMENT, save
from jagent.db import connect
from jagent.profile import active_profile

REPO = Path(__file__).resolve().parent.parent
PRIVATE_ROOT = Path(__file__).resolve().parent / "private"
FIT_SKIP_REASONS = {"too_senior", "irrelevant", "other"}
PRIVATE_NOTE = "never commit"

QUERY = """
    SELECT p.id, coalesce(p.title, '') AS title, coalesce(p.company, '') AS company,
           coalesce(p.locations, '{}') AS locations, coalesce(p.description, '') AS description, p.url,
           r.action, r.reason, r.note,
           a.posting_id AS analyzed_id, a.seniority, a.required_languages, a.employment_types, a.salary,
           a.evidence, coalesce(m.explanation, '') AS explanation
    FROM reviews r
    JOIN postings p ON p.id = r.posting_id
    LEFT JOIN posting_analysis a ON a.posting_id = p.id
    LEFT JOIN matches m ON m.posting_id = p.id AND m.profile_id = %s
    ORDER BY p.id
"""


def ensure_ignored(root, repo=REPO):
    # Private data must never land in a directory git would commit.
    probe = Path(root).resolve() / "probe.fixture"
    if subprocess.run(["git", "-C", str(repo), "check-ignore", "-q", str(probe)]).returncode != 0:
        raise ValueError(f"{root} is not ignored by git; refusing to write private data there")


def decision_for(action, reason):
    if action == "apply":
        return "apply"
    return "skip" if action == "skip" and reason in FIT_SKIP_REASONS else None


def export(connection, root):
    # Returns counts: kept by decision, plus excluded reviews by cause.
    profile = active_profile(connection)
    if profile is None:
        raise ValueError("Set a profile with jagent profile set first")
    profile_id, profile_text, _ = profile
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(QUERY, (profile_id,)).fetchall()
    kept, excluded, no_explanation = Counter(), Counter(), 0
    exported = []
    for row in rows:
        expected = decision_for(row["action"], row["reason"])
        if expected is None:
            excluded[f"{row['action']}/{row['reason'] or '-'}"] += 1
        elif row["analyzed_id"] is None:
            excluded["no analysis"] += 1
        else:
            exported.append((row, expected))
    if not exported:
        # Nothing is written or deleted, so pointing at the wrong database cannot wipe an existing export.
        raise ValueError(f"No exportable reviews; excluded: {dict(excluded) or 'none (no reviews)'}")
    root.mkdir(parents=True, exist_ok=True)
    # The first line is a comment because the evaluation tools drop it when they read the profile.
    (root / "profile.md").write_text(
        f"<!-- Private evaluation profile exported from the database; {PRIVATE_NOTE}. -->\n{profile_text}")
    for row, expected in exported:
        kept[expected] += 1
        no_explanation += not row["explanation"]
        name = f"{row['id']}.fixture"
        save(root / "postings" / name, {key: row[key] for key in
                                        ("id", "title", "company", "locations", "description", "url")},
             f"Private posting exported from the database; {PRIVATE_NOTE}.")
        save(root / "outputs" / name, {"analysis": {
            "seniority": row["seniority"], "required_languages": row["required_languages"],
            "employment_types": row["employment_types"], "salary": row["salary"],
            "evidence": row["evidence"], "explanation": row["explanation"]}},
             f"Private analysis exported from the database; {PRIVATE_NOTE}.")
        # The database is the source of truth, so every export rewrites the decision from the review.
        reason = (row["note"] or "").strip() or row["reason"] or "applied"
        save(root / "decisions" / name, {"expected": expected, "reason": reason}, DECISION_COMMENT)
    # A posting that is no longer exported (review changed to later, a rule skip, ...) loses all of its files.
    current = {f"{row['id']}.fixture" for row, _ in exported}
    removed = 0
    for directory in ("postings", "outputs", "decisions", "fit"):
        for path in (root / directory).glob("*.fixture"):
            if path.name not in current:
                path.unlink()
                removed += 1
    return {"reviews": len(rows), "kept": dict(kept), "excluded": dict(excluded),
            "no_explanation": no_explanation, "removed": removed}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="export_private")
    parser.add_argument("root", nargs="?", type=Path, default=PRIVATE_ROOT)
    args = parser.parse_args(argv)
    try:
        ensure_ignored(args.root, REPO)
        with connect() as connection:
            if connection.info.port == 5433:
                raise ValueError("Database port is reserved")
            connection.execute("SET TRANSACTION READ ONLY")
            result = export(connection, args.root)
    except ValueError as error:
        print(str(error))
        return 1
    kept = result["kept"]
    print(f"Reviews: {result['reviews']}; exported apply={kept.get('apply', 0)} skip={kept.get('skip', 0)} to {args.root}")
    print("Excluded: " + (", ".join(f"{key}={count}" for key, count in sorted(result["excluded"].items())) or "none"))
    if result["removed"]:
        print(f"Removed {result['removed']} files of postings that are no longer exported.")
    if result["no_explanation"]:
        print(f"{result['no_explanation']} exported postings have no stored explanation for the active profile.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
