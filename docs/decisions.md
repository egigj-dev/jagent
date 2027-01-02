<!-- Design decisions; each entry records the choice, alternative and reason. -->
# Design decisions

## A workflow with one LLM step

**Choice:** Deterministic collection and ranking, then one LLM analysis step.
**Alternative:** An agent system that browses and interprets every source.
**Why:** Reproducible collection is easier to test and maintain: “use the LLM to
write the parser, not to be the parser”.

## Postings as the seam

**Choice:** The postings table separates collecting from judging.
**Alternative:** Fetch, rank and explain inside each source adapter.
**Why:** Collection can retry independently; every source shares the same judging logic.

## Deduplication

**Choice:** Normalize company and title, merging other URLs and locations.
**Alternative:** Treat each source URL as a separate opportunity.
**Why:** Cross-posted roles should appear once without losing application links or locations.

## Section scoring

**Choice:** One embedding per profile section, with max-over-sections scoring.
**Alternative:** One embedding for the entire profile, or averaging section scores.
**Why:** A strong match to one area of experience should survive unrelated sections.

## Relative shortlist

**Choice:** Percentile >= 97 plus a similarity floor.
**Alternative:** A fixed similarity threshold alone.
**Why:** Relative ranking adapts to the candidate pool while the floor rejects weak matches.

## Evidence-backed extraction

**Choice:** Structured LLM extraction with verbatim evidence validation.
**Alternative:** Free-form explanations accepted without checking source text.
**Why:** Schema checks and source evidence make unsupported claims easier to reject.

## Facts and views

**Choice:** Store facts such as `expires_at`; compute views such as “days left”.
**Alternative:** Persist relative display values.
**Why:** Relative values become stale as time passes; timestamps remain useful in UTC.

## Meaningful health checks

**Choice:** Account for ATS and early-stopping exceptions; tolerate up to 10% retry
failures, but fail when every attempt fails.
**Alternative:** Require positive counts everywhere and fail on any retry.
**Why:** Empty ATS boards and stopping at known jobs can be normal; small transient
failures should retry without hiding a broad outage.

## Profile versions

**Choice:** Store every activation; filters-only changes reuse explanations.
**Alternative:** Overwrite the active profile and regenerate every explanation.
**Why:** Version history preserves context, while unchanged profile text avoids redundant analysis.

## Home-connection imports

**Choice:** Collect bot-protected sources from a home connection and import files.
**Alternative:** Fetch every source directly from the server.
**Why:** Some sites block data-center traffic; file imports keep that collection boundary explicit.

## An agent graph beside the pipeline

**Choice:** A per-posting LangGraph (analyze, salary, fit, threshold, draft, approve) next to the daily
pipeline, with injected LLM steps.
**Alternative:** Turning the whole daily run into an agent, or calling LLMs directly from the pipeline.
**Why:** The graph adds judgement where it helps, fit and drafting, while collection and ranking stay
deterministic. Injected steps keep every node testable without a model.

## Rules for rules, LLM for judgement

**Choice:** Salary, threshold and location are plain code; fit and drafting are the LLM's.
**Alternative:** Let the LLM weigh salary and location inside its fit score.
**Why:** Hard rules are cheaper, testable and never drift. Reviews showed most skips were location
decisions, which belong in `filters.json`, not in the model's score.

## A person approves every draft

**Choice:** `interrupt()` before any outward action; only an exact `"approved"` resume approves, and the
approve node is never retried.
**Alternative:** Send automatically above a score threshold.
**Why:** Postings are untrusted text, so a prompt injection must never reach an action. Failing closed on
anything but the exact word keeps typos and attacks from approving.

## Recorded evaluations

**Choice:** Commit human labels and recorded model outputs; compute metrics offline and gate CI on them.
**Alternative:** Call the live model in CI, or judge changes by eye.
**Why:** Offline replays are free, deterministic and need no secrets in CI. A prompt hash marks
recordings stale, so a prompt change cannot pass on old outputs.

## A read-only MCP tool over stdio

**Choice:** One MCP tool, `score_job`, that only scores, served over stdio.
**Alternative:** Expose drafting or applying, or serve MCP over HTTP.
**Why:** Least privilege: other agents can use the scorer without gaining any action. Stdio opens no
port; remote clients connect through SSH.

## A file lake for skill counts

**Choice:** Copy postings to Parquet files in three layers and count skills there with DuckDB and plain SQL.
**Alternative:** Run the counts on the live Postgres, or use Spark.
**Why:** Searching every job text for dozens of patterns would compete with the dashboard for the same small
server. A saved copy also keeps what a posting said before it changed. The data fits on one machine, so Spark
would add a cluster to look after and no speed. [Details](skill-lake.md).
