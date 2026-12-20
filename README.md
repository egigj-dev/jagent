<!-- Project overview; detailed setup and design documentation lives under docs/. -->
# jagent

## Summary

A personal job-search pipeline that collects postings, ranks them against your
profile, and explains a shortlist in a local dashboard.

Built with Python, PostgreSQL and pgvector.

## Screenshot

TODO: Add an anonymized dashboard screenshot.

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

See the [architecture and diagrams](docs/architecture.md).

## Key design decisions

Deterministic source parsers, section-based profile matching, and one LLM analysis
step with evidence validation. [Decisions and alternatives](docs/decisions.md).

## Results

TODO: Add shortlist relevance, time saved, API costs and application outcomes.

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

TODO: Measure relevance and costs, add a dashboard screenshot, and review source coverage.
