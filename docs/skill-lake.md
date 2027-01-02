<!-- Explains the skill lake: its question, layers, quality checks, choices and limits. -->
# Skill lake

**The question it answers:** which skills do the jobs I collect ask for, and is that changing?

jagent already collects postings every day, but Postgres only holds the latest version of each one, and the
dashboard only looks at today's shortlist. The lake keeps the history and counts skills over it.

## How it works

```mermaid
flowchart LR
    pg[("Postgres<br/>postings table")] -->|"new and changed rows"| bronze["Bronze<br/>raw rows, one folder per day"]
    bronze -->|silver.sql| silver["Silver<br/>one clean row per job,<br/>with role and skills"]
    silver -->|gold.sql| gold["Gold<br/>counts per month,<br/>role and skill"]
    gold --> checks{"checks.sql<br/>all pass?"}
    checks -->|yes| publish["Replace silver and gold files"]
    checks -->|no| keep["Keep the last good files,<br/>say what failed"]
```

| Layer | File | What happens |
| --- | --- | --- |
| Bronze | `bronze/postings/day=2027-01-02/postings.parquet` | Rows are copied as they are. Nothing is cleaned, so a later mistake can always be redone from here. |
| Silver | `silver/postings.parquet` | HTML is removed, the same job from several sources or days becomes one row, and the title decides the role. Each skill in [`skills.json`](../jagent/lake/skills.json) is looked for in the text. |
| Gold | `gold/skill_demand.parquet` | For each month, role and skill: how many jobs, how many name the skill, and the share. |

The code is one Python file and three SQL files in [`jagent/lake/`](../jagent/lake/). DuckDB, a database that
runs inside the Python process, reads and writes the files.

## Choices worth explaining

- **Only new rows are copied.** Each run looks up the newest `last_seen` already saved and copies what came
  after it. The first run copies everything.
- **Running twice is safe.** A second run on the same day replaces that day's folder instead of adding to it.
- **Check first, then publish.** Silver and gold are built aside. If a check fails, the command stops with the
  reason, and the last good files stay in place.
- **Parquet files.** They store each column together and compress well, so a count over one column doesn't read
  every job description. Many tools can open them, including Spark and Athena.
- **DuckDB and not Spark.** Spark is for data that doesn't fit on one machine. In a local test, 40,000 postings
  were cleaned and counted in about 15 seconds.

## Quality checks

| Check | What it catches |
| --- | --- |
| Every posting has a source and an ID | A broken collector |
| No job is listed twice | A mistake in the merge, which would count a job twice |
| No job is lost between bronze and silver | A filter that drops rows by accident |
| First seen is a real date, before last seen | A wrong clock or time zone |
| At most half of the jobs have no text | A source that changed its format |

If a day's raw rows are bad, fix the cause, delete that day's folder and any later ones, and run
`jagent lake` again. It copies those rows from Postgres once more.

## Limits

- A skill is counted when the text names it. "Nice to have" counts the same as "required".
- The months follow the day jagent first saw a job, so the first month also holds older jobs.
- Postings without text are left out of both sides of the share.
- The counts describe the sources jagent reads, not the whole job market.
- Only the `postings` table is copied. The profile, matches and reviews stay in Postgres.
- It isn't part of the daily run yet. Run it by hand or from cron after `jagent daily`.

## Where the idea comes from, and what isn't here

The layers and the checks follow the design of GreenTrack, a team project on AWS that used S3, Glue, Glue Data
Quality and Athena. This version runs on one machine and uses no cloud service. The folder layout is the one Athena
expects, so the same files could move to S3 later.
