# Command-line entry point; schema_path locates the SQL used by init-db.
import argparse
from datetime import UTC, datetime
from pathlib import Path

from jagent import lake
from jagent.db import connect
from jagent.analysis import analyze
from jagent.health import WARNING_ONLY_SOURCES, check_health, duapune_freshness, operational_problems
from jagent.filters import filter_report
from jagent.profile import set_profile
from jagent.matching import match
from jagent.pipeline import daily, processing_outcome
from jagent.runner import SOURCES, backfill_dedupe, run


def retry_exit_code(failures, attempted):
    if not failures:
        return 0
    print(f"warning: {failures} retried next run")
    return int(processing_outcome(failures, attempted) == "failed")


def update_lake():
    folder = lake.lake_dir()
    copied = lake.extract(datetime.now(UTC).date().isoformat(), folder)
    counts = lake.build(folder)
    print(f"Copied {copied} new or changed postings. The lake holds {counts['silver']} jobs; all checks passed.")
    return 0


def show_skills(role):
    rows = lake.skill_demand(lake.lake_dir(), [role] if role else lake.ROLES)
    print(f"{rows[0][2] if rows else 0} {role or 'data, ML and AI engineer'} postings")
    for skill, named, _, share in rows:
        if named:
            print(f"{skill:26}{named:6}{share:7.0%}")
    return 0


def main():
    parser = argparse.ArgumentParser(prog="jagent")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("daily", help="Run the pipeline: success=0, degraded=2, failed=1")
    commands.add_parser("init-db", help="Create the database tables if absent")
    commands.add_parser("health", help="Check the latest source runs for problems")
    commands.add_parser("filter-report", help="Report active postings passing profile filters")
    commands.add_parser("match", help="Embed and rank postings against the active profile")
    commands.add_parser("analyze", help="Extract job facts and explain queued matches")
    commands.add_parser("lake", help="Copy postings into the lake and count the skills they ask for")
    skills_parser = commands.add_parser("skills", help="Show which skills the collected jobs ask for")
    skills_parser.add_argument("--role", choices=lake.ROLES)
    commands.add_parser("serve", help="Serve the review dashboard on 127.0.0.1:8000")
    profile_parser = commands.add_parser("profile", help="Store profile versions")
    profile_commands = profile_parser.add_subparsers(dest="profile_command", required=True)
    profile_set = profile_commands.add_parser("set", help="Store a new active profile version")
    profile_set.add_argument("text_path")
    profile_set.add_argument("filters_path")
    run_parser = commands.add_parser("run", help="Fetch and store job postings")
    run_parser.add_argument("--source", choices=sorted(SOURCES))
    args = parser.parse_args()
    if args.command == "daily":
        return daily()
    if args.command == "serve":
        import uvicorn
        uvicorn.run("jagent.dashboard:app", host="127.0.0.1", port=8000)
        return 0
    if args.command == "analyze":
        try:
            result = analyze()
        except ValueError as error:
            print(str(error))
            return 1
        return retry_exit_code(result["failures"], result["analyzed"] + result["failures"])
    if args.command == "match":
        try:
            result = match()
        except ValueError as error:
            print(str(error))
            return 1
        return retry_exit_code(result["batches_skipped"], result["batches_attempted"])
    if args.command in ("lake", "skills"):
        try:
            return show_skills(args.role) if args.command == "skills" else update_lake()
        except ValueError as error:
            print(str(error))
            return 1
    if args.command == "profile":
        profile_id = set_profile(args.text_path, args.filters_path)
        print(f"Profile version {profile_id} is active.")
        return 0
    if args.command == "filter-report":
        filter_report()
        return 0
    if args.command == "health":
        problems = operational_problems(check_health(), None, duapune_freshness())
        failed = False
        for problem in problems:
            if problem.partition(":")[0] in WARNING_ONLY_SOURCES or problem.startswith("Duapune import:"):
                print(f"warning: {problem}")
            else:
                print(problem)
                failed = True
        return int(failed)
    if args.command == "run":
        results = run(args.source)
        for result in results:
            print(f"{result['source']}: status={result['status']} "
                  f"fetched={result['fetched']} new={result['new']}")
            if result["error"]:
                print(result["error"])
        return int(any(result["status"] == "error" for result in results))
    schema_path = Path(__file__).resolve().parent.parent / "schema.sql"
    with connect() as connection:
        connection.execute(schema_path.read_text())
        backfill_dedupe(connection)
    print("Database initialized.")
