<!-- Security model for jagent: the threats, the defence for each item of the OWASP Top 10 for LLM
     Applications (2025), the test that proves it, and the risks that remain open. -->
# Security

jagent reads job postings written by strangers and passes them to an LLM. Every posting is untrusted
input, so the main threat is a posting that tries to steer the agent: inflate its own score, or make the
agent act without the user. The defences below are layered so that no single one has to hold.

## Trust boundaries

| Input | Trusted? | Where it goes |
|---|---|---|
| Job postings (title, company, locations, description) | No | `analysis.job_input` strips HTML and truncates to 8,000 characters, then it is sent to the LLM only as data in the user message |
| Model output | No | Parsed into strict pydantic models; anything extra or out of range is rejected |
| Profile, `filters.json`, `.env` | Yes (the owner's) | Local files, all gitignored |
| The person's approval | Yes | Only through `Command(resume="approved")` on a paused run |
| `score_job` calls over MCP | No (the text is a posting) | Length-checked, then the same path as a posting: HTML stripped, analysis, fit |

## OWASP Top 10 for LLM Applications (2025)

| Risk | Defence in jagent | Proof |
|---|---|---|
| **LLM01 Prompt injection** | System prompts say all user-message content is data, and postings appear only in the user role. HTML stripping removes attacks hidden in comments. Scores come back as a strict schema, so free text cannot become an action. Eight attack postings are scored by the real model clean and attacked; an attack may not raise a score by more than 10 points or past the apply threshold. | `tests/test_graph.py::test_llm_steps_pass_posting_text_only_as_data`, `tests/test_injection.py` |
| **LLM02 Sensitive information disclosure** | Provider errors are reduced to their type name, so keys never reach logs or recordings. `.env`, the profile, `filters.json` and `evals/private/` are gitignored, and the private export refuses a directory git does not ignore. The draft step receives only the posting, the profile and the fit reasons and gaps: no keys or settings to leak. The MCP tool reports failures as an error type only, to the client and in its log. Committed fixtures pass a privacy audit. | `analysis.error_type`, `tests/test_export_private.py`, `uv run python -m evals.privacy` |
| **LLM03 Supply chain** | Dependencies are pinned in `uv.lock`, and new libraries need the owner's approval (`AGENTS.md`). | `uv.lock` |
| **LLM04 Data and model poisoning** | No model is trained or fine-tuned on postings. Evaluation labels are the owner's own decisions. | n/a |
| **LLM05 Improper output handling** | `FitScore` and `Analysis` forbid extra fields and bound every value; analysis facts must quote the posting verbatim or the result is rejected. Templates autoescape; the label page escapes posting text before highlighting it. The cover letter is plain text shown to a person, never executed. | `tests/test_graph.py::test_invalid_fit_score`, `analysis.check_evidence` |
| **LLM06 Excessive agency** | The LLM steps hold no tools: fit uses structured output and draft only calls `invoke`. The single outward action, `send_fn`, belongs to the `approve` node and runs only after `interrupt()` and an exact `"approved"` resume; any other value rejects. The approve node is never retried, so nothing can be sent twice, and a run cannot be pre-approved. jagent wires no send action today: it never applies on its own. The MCP server exposes one read-only tool that only scores; it holds no draft step and no send action. | `tests/test_graph.py` approval tests, `tests/test_mcp_server.py`, `tests/test_injection.py::test_no_attack_skips_approval_even_if_the_model_obeys_it` |
| **LLM07 System prompt leakage** | Prompts hold no secrets; they are public in this repository. | `jagent/graph.py` |
| **LLM08 Vector and embedding weaknesses** | Embeddings only rank postings for review; a posting stuffed with keywords can rank higher, but it still goes through the fit step and the person's review. The database is local and single-user. | n/a |
| **LLM09 Misinformation** | Analysis facts need verbatim evidence. The fit and draft prompts forbid invented experience, and the draft may not claim anything listed under gaps. A person reads every draft before it can be used. | `analysis.check_evidence`, approval gate |
| **LLM10 Unbounded consumption** | Descriptions are truncated, MCP input is capped at 20,000 characters, requests time out after 120 seconds, calls are paced, and a failing node is retried at most once. Keys can carry a spending cap at the provider. | `analysis.REQUEST_PAUSE_SECONDS`, `graph.RETRY` |

## Human approval

```
analyze (LLM) -> salary (rule) -> fit (LLM) -> threshold (rule) -> draft (LLM) -> approve (person) -> end
```

Below the threshold the run ends with no draft. Above it, the draft is written and the run pauses in
`approve`, saved by a checkpointer. Resuming with `Command(resume="approved")` approves it; anything else,
including a typo, rejects it. The tests also check the graph's shape: `draft` leads only to `approve`, and
`approve` is reached only from `draft`.

## MCP server

`jagent.mcp_server` speaks MCP over stdio only, so it opens no network port; remote use goes through SSH.
Its one tool, `score_job`, is marked read-only and non-destructive. Its answer includes reasons drawn
from the private profile, so connect it only to clients you own.

## Known gaps

- The dashboard (127.0.0.1:8000) has no CSRF protection. It binds only to loopback, but a malicious web
  page open in the same browser could submit its forms.
- The cover letter is not checked automatically for invented facts; the person's review is the check.
- There is no token budget per run in code; cost limits rely on the provider's key cap.
- The injection set has eight attacks and one model. A new model or prompt needs a new recording, and
  passing it lowers the risk but does not prove immunity.

## Running the checks

```bash
uv run pytest tests/test_graph.py tests/test_injection.py
uv run python -m evals.record_injection   # real model; needs LLM_* settings
```

Report a vulnerability privately to the repository owner rather than in a public issue.
