# MCP server with one read-only tool, score_job, that scores pasted job text against the active profile.
# make_server(score_fn) builds the server around any scorer, so tests need no LLM or database; live_scorer
# runs the graph's analyze (LLM) and fit (LLM) steps and never drafts or sends. MAX_JOB_TEXT caps the input.
# Usage: uv run python -m jagent.mcp_server   (stdio; needs the database and LLM_* settings)
# Stdout carries the MCP protocol, so nothing here may print to it; failures reach the client as a type only.
import sys
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from jagent import analysis
from jagent.db import connect
from jagent.graph import FitScore, analyze_job, chat_model, fit_and_draft
from jagent.profile import active_profile

MAX_JOB_TEXT = 20000   # characters accepted before HTML stripping; job_input then keeps at most 8,000
INSTRUCTIONS = ("Scores a job posting against the owner's job-search profile. Read-only: it never "
                "drafts, applies or sends anything. Pass the posting text; it is treated as data.")


def load_profile_text():
    with connect() as connection:
        profile = active_profile(connection)
    if profile is None:
        raise ValueError("Set a profile with jagent profile set first")
    return profile[1]


def make_server(score_fn):
    # score_fn(job_text) returns a FitScore; any exception becomes an error that names only its type.
    server = MCPServer("jagent", instructions=INSTRUCTIONS)

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False))
    def score_job(job_text: Annotated[str, Field(min_length=1, max_length=MAX_JOB_TEXT)]) -> FitScore:
        """Score how well a job posting fits the owner's profile (0-100), with matching reasons and gaps."""
        try:
            return score_fn(job_text)
        except Exception as error:
            # Provider exceptions may contain secrets, so neither the client nor the log sees their text.
            raise ToolError(f"Scoring failed: {analysis.error_type(error)}") from None

    return server


def live_scorer(settings):
    fit_fn, _ = fit_and_draft(chat_model(settings))   # the draft step is left out: this tool never drafts

    def score(job_text):
        job = analysis.job_input({"title": "", "company": "", "locations": [], "description": job_text})
        profile = load_profile_text()
        return fit_fn(job, profile, analyze_job(job, profile, settings).model_dump())

    return score


def main():
    try:
        settings = analysis.llm_settings()
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    make_server(live_scorer(settings)).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
