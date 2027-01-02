<!-- Project overview; detailed setup and design documentation lives under docs/. -->
# jagent

## Summary

A personal job-search pipeline that collects postings, ranks them against your
profile, and explains a shortlist in a local dashboard. A LangGraph agent scores
fit and drafts cover letters, and a person approves every draft before anything
can be sent.

Built with Python, PostgreSQL, pgvector, LangGraph and MCP.

## Problem

The same jobs appear across multiple boards. Finding relevant roles and tracking
applications should take less time than reviewing every listing by hand.

## How it works

```mermaid
flowchart LR
    sources["APIs, RSS, HTML and imports"] --> collect["Collect and deduplicate"]
    collect --> postings[("Postings · PostgreSQL")]
    postings --> rank["Filter and rank · pgvector"]
    profile["Your profile and preferences"] --> rank
    rank --> explain["LLM analysis · validated evidence"]
    explain --> review["Dashboard · review and track applications"]
```

Per posting, an agent graph adds judgement on top:

```mermaid
flowchart LR
    analyze["analyze · LLM"] --> salary["salary · rule"] --> fit["fit · LLM"]
    fit -->|"score ≥ threshold"| draft["draft · LLM"] --> approve{{"approve · person"}}
    fit -->|below| done(["end"])
```

Rules are plain code and judgement is the LLM. Every draft pauses for human
approval; only an exact "approved" lets the single outward action run, and none is
wired, so jagent never applies on its own. See the
[architecture and diagrams](docs/architecture.md).

## Key design decisions

Deterministic source parsers, section-based profile matching, and LLM steps with
evidence validation. Hard rules (salary, location, threshold) stay in code; a person
approves every draft. [Decisions and alternatives](docs/decisions.md).

## Evaluation and security

- **Fit evaluation** ([evals/](evals/README.md)): human apply/skip labels and
  recorded model scores, with a threshold sweep. Once a baseline is committed, CI
  fails if accuracy drops or the prompt changes without a new recording; it waits
  on enough fit-only labels.
- **Prompt injection:** eight attack postings are scored clean and attacked by the
  real model; CI fails if an attack raises a score by more than 10 points. The
  largest change recorded was +5.
- **[SECURITY.md](SECURITY.md)** maps each defence to the OWASP Top 10 for LLM
  applications, with the test that proves it and the known gaps.

## Results

- The pipeline runs daily on a small VPS under a systemd timer.
- About 520 tests run in CI, including the approval rules, which are checked by
  deliberately breaking them and confirming the tests fail.
- Prompt injection: none of the eight recorded attacks raised a fit score by more
  than 5 points, and none can skip human approval.
- Fit accuracy is not measured yet. A first labelling round showed that most
  skips were location decisions, so location is being moved into the rules before
  the model is evaluated on fit alone.

## Setup

Requires Python 3.12+, uv, Docker and Docker Compose.

```bash
uv sync --group dev
cp .env.example .env
cp profile.example.md profile.md
cp filters.example.json filters.json
```

Edit those files with your database credentials, API settings and search profile.
Then follow the [setup guide](docs/setup.md) to start the database, run the
pipeline and open the dashboard. It also covers tests and optional deployment.

### Which skills do the jobs ask for?

```bash
uv run jagent lake                          # copy new postings into the lake and recount
uv run jagent skills --role data_engineer   # print the counts
```

`jagent lake` keeps the collected postings as Parquet files in three layers and publishes new counts only
when its quality checks pass. It runs on your own machine, and nothing is sent anywhere.
[How it works and why](docs/skill-lake.md).

### MCP server

`uv run python -m jagent.mcp_server` starts an MCP server over stdio with one
read-only tool, `score_job`. It scores pasted job text against your active profile
(0-100, with reasons and gaps) and never drafts, applies or sends anything. To
use it from Claude Desktop on another machine, run it over SSH:

```json
{"mcpServers": {"jagent": {"command": "ssh",
  "args": ["you@your-server", "cd ~/jagent && ~/.local/bin/uv run --quiet python -m jagent.mcp_server"]}}}
```

## Limitations

Source formats can change, and some sites require imports from a home connection.
Ranking and explanations need human review. Profile text and job descriptions
are sent to the configured API providers. The dashboard is intended for local access.

## Roadmap

- Filter postings by work location with a rule instead of the model.
- Collect apply/skip feedback from the dashboard and publish a fit-accuracy baseline.
- Run the agent graph in the daily pipeline.
- Keep the skill lake on S3 and query it with Athena, set up with Terraform.
- Deploy to AWS with SAM and track model cost and latency.
