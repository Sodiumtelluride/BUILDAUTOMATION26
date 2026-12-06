# BUILD UMass — Agent Pipeline

LangGraph automation pipeline for the BUILD UMass nonprofit consulting platform.
Generates full websites (design → code → content → SEO) with a human review gate
before deployment.

## Directory Structure

| Path | Purpose |
|------|---------|
| `pipeline/state.py` | Single Pydantic v2 state model shared across all nodes |
| `pipeline/contracts.py` | Per-stage input/output contracts and readiness checks |
| `pipeline/config.py` | Per-node model/retry/budget config, env-overridable |
| `pipeline/nodes/` | One module per stage node (`intake.py`, `design.py` and `code_generation.py` are implemented) |
| `pipeline/graph.py`, `pipeline/run.py` | The demo-site graph and its one-shot entrypoint (see "One-click demo site") |
| `pipeline/template_spec/` | Intake answers → Claude prompt → `design-spec.json` in the site template's contract. Used by the DESIGN node and the CLI (mock provider by default) |
| `tests/fixtures/` | Realistic JSON snapshots for unit testing |
| `pyproject.toml` | Python project metadata and dependencies |

## State Flow

```
raw_form_payload + org_id
         │
         ▼
   ┌─────────────┐
   │   INTAKE    │  PENDING → RUNNING
   │             │  writes: intake_output
   └──────┬──────┘
          │
          ▼
   ┌─────────────┐
   │   DESIGN    │  RUNNING → RUNNING
   │             │  writes: design_output
   └──────┬──────┘
          │
     ┌────┴────┐   (parallel branches)
     │         │
     ▼         ▼
┌──────────┐ ┌─────────┐
│  CODE    │ │ CONTENT │  RUNNING → RUNNING
│ GENERATE │ │         │  each writes its own output field
└────┬─────┘ └────┬────┘
     │             │
     └──────┬──────┘
            │
            ▼
      ┌──────────┐
      │   SEO    │  RUNNING → RUNNING
      │          │  requires: content_output + code_generation_output
      └─────┬────┘
            │
            ▼
   ┌─────────────────┐
   │  APPROVAL_GATE  │  RUNNING → AWAITING_REVIEW
   │                 │  pipeline PAUSES — human reviews preview_url
   └────────┬────────┘
            │
            │  reviewer sets approved=True via Next.js dashboard
            │  orchestrator sets status=APPROVED and resumes graph
            │
            ▼
   ┌──────────────┐
   │  DEPLOYMENT  │  APPROVED → COMPLETED
   │              │  writes: deployment_output
   └──────────────┘
```

**Parallel execution note:** CODE_GENERATION and CONTENT can run concurrently
once design_output is available. Wire them as a fan-out from DESIGN and use a
fan-in join node before SEO.

## Append-Only State Contract

Each node receives the full `PipelineState` and **must return only the dict key
it owns**. LangGraph merges partial dicts into state.

```python
# Correct — node returns only its output field
def run_design(state: PipelineState) -> dict:
    validate_state_for_stage(StageEnum.DESIGN, state)
    # ... do work ...
    return {"design_output": DesignOutput(page_map=..., component_patterns=[...])}

# Wrong — never return the full state or touch another node's field
def run_design(state: PipelineState) -> dict:
    state.design_output = DesignOutput(...)   # mutates state directly
    return state.model_dump()                  # overwrites all fields
```

## Adding a New Stage Node

1. **Add to `StageEnum`** in `pipeline/state.py`:
   ```python
   class StageEnum(str, Enum):
       ...
       MY_NEW_STAGE = "MY_NEW_STAGE"
   ```

2. **Add an output model** in `pipeline/state.py`:
   ```python
   class MyNewStageOutput(BaseModel):
       result_field: str
       generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
   ```

3. **Add the output field** to `PipelineState`:
   ```python
   my_new_stage_output: Optional[MyNewStageOutput] = None
   ```

4. **Register a contract** in `pipeline/contracts.py`:
   ```python
   STAGE_CONTRACTS[StageEnum.MY_NEW_STAGE] = StageContract(
       stage=StageEnum.MY_NEW_STAGE,
       required_fields=["some_upstream_output"],
       output_fields=["my_new_stage_output"],
       pre_status=JobStatus.RUNNING,
       post_status=JobStatus.RUNNING,
   )
   ```

5. **Add default config** in `pipeline/config.py` under `_DEFAULTS`:
   ```python
   "MY_NEW_STAGE": {
       "model_id": "claude-haiku-4-5-20251001",
       "token_budget": 8_000,
       "cost_budget_usd": 0.05,
   },
   ```

6. **Create the node** in `pipeline/nodes/my_new_stage.py`:
   ```python
   from pipeline.state import PipelineState, StageEnum, MyNewStageOutput
   from pipeline.contracts import validate_state_for_stage
   from pipeline.config import get_node_config

   def run_my_new_stage(state: PipelineState) -> dict:
       validate_state_for_stage(StageEnum.MY_NEW_STAGE, state)
       config = get_node_config("MY_NEW_STAGE")
       # ... call LLM, do work ...
       return {"my_new_stage_output": MyNewStageOutput(result_field="...")}
   ```

7. **Wire it into the graph** in `pipeline/graph.py` (when you build it):
   ```python
   graph.add_node("my_new_stage", run_my_new_stage)
   graph.add_edge("upstream_node", "my_new_stage")
   ```

8. **Add a fixture** in `tests/fixtures/` showing valid state after this stage runs.

## Validating State Readiness

```python
from pipeline.contracts import validate_state_for_stage, STAGE_CONTRACTS
from pipeline.state import PipelineState, StageEnum
import pathlib

state = PipelineState.model_validate_json(
    pathlib.Path("tests/fixtures/intake_complete.json").read_text()
)

# Check readiness without raising
ready, missing = STAGE_CONTRACTS[StageEnum.DESIGN].is_ready(state)
print(ready)    # True
print(missing)  # []
# The DESIGN node also needs intake_output.project_spec in the {intake, notes} shape written by
# pipeline.template_spec.intake_mapping.to_project_spec; any other shape is flagged for human review.

# Raise on failure (use this inside nodes)
validate_state_for_stage(StageEnum.DESIGN, state)

# Check something that isn't ready yet
ready, missing = STAGE_CONTRACTS[StageEnum.SEO].is_ready(state)
print(ready)    # False
print(missing)  # ['content_output', 'code_generation_output']
```

## Intake to design-spec.json (demo flow)

Turns a stored intake (the `{version, answers, attachments, jobId}` blob the intake API writes) into the
`design-spec.json` that `../BUILD_TEMPLATE_REPO` builds a site from. The contract (JSON Schema and section
catalog) is vendored from the template under `pipeline/template_spec/template/`; `pytest` checks it is in sync
when `BUILD_TEMPLATE_REPO` points at a checkout.

```bash
# 1. Generate a spec. The default provider is a mock that replies with tests/fixtures/template_design_reply_valid.json.
python -m pipeline.template_spec.cli --answers tests/fixtures/intake_answers_complete.json --out /tmp/design-spec.json

# 2. Build the site from it (scaffold placeholder content, apply tokens, lint, typecheck, build).
scripts/build_site_from_spec.sh /tmp/design-spec.json            # template dir defaults to ../BUILD_TEMPLATE_REPO

# Manual path: write the prompt, paste system.md then user.md into Claude Code, save its reply, then check it.
# --out writes the final spec (the reply's {text, field} assumptions become the plain strings the template expects).
python -m pipeline.template_spec.cli --answers tests/fixtures/intake_answers_complete.json --print-prompt /tmp/prompt
python -m pipeline.template_spec.cli --answers tests/fixtures/intake_answers_complete.json \
  --validate /tmp/claude-reply.json --out /tmp/claude-spec.json
```

`--provider ollama` calls a local model through Ollama (JSON mode, temperature 0, 32k context); the model is
`AGENT_LOCAL_MODEL_ID`, default `qwen2.5:32b-instruct` (`pipeline/config.py`). The local model is a stand-in until
there is an API key: on an M5 Max it writes about 14 tokens/s, so a run takes ~15 minutes, and its first attempt
usually misses a feature section that the repair round then adds. The 14B is twice as fast but valid only about half
the time. `--provider anthropic` calls the
Messages API through `langchain_anthropic` with the DESIGN node's model (`ANTHROPIC_API_KEY` from Doppler). It is
wired but not yet exercised end-to-end.

### What the DESIGN node adds around the spec

`pipeline/nodes/design.py` runs the same generate / validate / repair loop and writes `DesignOutput`:

- **Logo colors (BUI-71).** With a logo and no brand colors, the logo is fetched (direct `https://` only) and its
  two main colors become `brand_colors`; `brand_colors_source` records `"intake"` or `"logo"`. The colors are
  reused on reruns while the logo URL is unchanged. A logo that cannot be fetched or read adds a
  `logo_unreadable` flag to the spec. Intake uploads are stored as `supabase://` URLs, which the fetcher cannot
  read yet (BUI-93), so today every uploaded logo gets that flag.
- **Reruns.** `reviewer_notes` always go into the prompt. When `design_output` already holds a spec, the previous
  spec goes in too and `revision` goes up by one. Surviving sections must keep their ids (`template_spec/revisions.py`): an
  unambiguous regenerated id is written back in code; an ambiguous one costs the repair round, then the job is
  flagged for human review.
- **Source log.** `source_log` has one row per value in the spec saying where it came from: `intake`, `logo`,
  `rule` or `claude` (`template_spec/sources.py`). It is append-only across revisions. It lives only in pipeline
  state for now, so that state has to be stored durably; a table comes when the admin console reads the log.

### One-click demo site (local)

The graph in `pipeline/graph.py` runs `INTAKE → DESIGN → CODE_GENERATION` unattended:

- **INTAKE** maps the stored blob to `project_spec` (no model call).
- **DESIGN** asks the model for the spec.
- **CODE_GENERATION** clones the template's committed HEAD into the job folder, runs `npm ci` and
  `scripts/build_site_from_spec.sh`, and starts `next start` on a free port.

A `review_flag` (unmappable answers, or no valid spec after the repair round) ends the run early. Advisory spec
flags such as `logo_unreadable` do not: the site still builds.

**From the admin console.** Set these where the console runs (in `.env.local` on the demo laptop):

```bash
DEMO_SITES_DIR=/Users/<you>/build-demo-sites   # turns the button on; one folder per intake
# optional:
AGENT_PROVIDER=ollama                          # anthropic once there is a key (then also set ANTHROPIC_API_KEY), or mock
AGENT_LOCAL_MODEL_ID=qwen2.5:72b-instruct      # the local model (default qwen2.5:32b-instruct)
AGENT_PYTHON=/path/to/python                   # default: agent/.venv/bin/python
BUILD_TEMPLATE_SOURCE=/path/or/git/url         # default: ../BUILD_TEMPLATE_REPO (committed HEAD only)
```

A new submission from `/intake` starts a build on its own: the submitter's status page follows it, then sends them
to `/intake/designs/<reference>` to pick one of the families, and the choice is saved as `design_choice` (shown on
the intake page in the console). To build one by hand,
open an intake under `/intakes` and press **Generate demo site** at the bottom. The run is detached from the
console: reload the page to see it finish. The row's `demo_url`, `demo_status` and `demo_error` are filled from the
job folder's `result.json` on the next page load, so restarting `next dev` mid-run is safe.

The model picks one theme family for the spec; the build then moves that spec into every family the template
offers (`pipeline/template_spec/variants.py`: type ids change by role, blocks follow the catalog, and the fonts and
radius of a family's `theme-presets/<family>.json` apply where the template ships one) and builds and serves each.
The intake page shows one scaled live preview per family with the agent's pick marked; `demo_url` is that pick,
and the other URLs are read from `result.json` (`variants: [{family, url}]`). The agent gets only
`PATH`, `HOME` and `AGENT_*`/`OLLAMA_*`/`BUILD_TEMPLATE_SOURCE`, and `ANTHROPIC_API_KEY`, never the console's `DATABASE_URL` or other secrets.

**From the shell**, with the same job-folder layout:

```bash
python -m pipeline.run --job-dir /tmp/demo-job --provider mock < tests/fixtures/intake_answers_complete.json
```

The job folder holds `intake.json`, `design-spec.json` (the model's spec), `specs/<family>.json` (one per family),
`template/` (the clone `npm ci` ran in), `sites/<family>/` (one built site per family; `node_modules` is a
copy-on-write copy of the template's, because Turbopack refuses one that resolves outside the project), `build.log`,
`server-<family>.log`, `run.log`, `state.json` (final pipeline state with the source log) and `result.json`.
Generating again for the same intake stops all of its previous servers. Demo URLs stop working when the laptop
restarts; generate again to bring them back.

### Content Agent (page copy)

The run's last step is the Content Agent (`pipeline/content/`, node `pipeline/nodes/content.py`). It is a model in a
tool-calling loop: it reads the agent-selected family's built site outline, writes each section's placeholder blocks from the intake answers
(every value is checked against its block's kind and `max_chars` before it is saved, and rejected ones go back to the
model), names the site, and calls `finish`. Then the demo is rebuilt and restarted on the same port.

The model writes once. The other four families show the same sections and blocks in another look, so each takes that
copy block for block and is rebuilt and restarted the same way: all five demos carry the same wording. A family whose
build rejects the copy keeps its placeholders and gets its own `content_rejected_by_build` flag.

| `--content-provider` | Model | Needs |
|---|---|---|
| `ollama` (testing) | `AGENT_LOCAL_MODEL_ID` (default `qwen2.5:32b-instruct`) | Ollama running with that model pulled |
| `anthropic` (production) | `AGENT_CONTENT_MODEL_ID` (default in `config.py`) | `ANTHROPIC_API_KEY` |
| `mock` | scripted, drives the same loop offline | nothing |

The default is `AGENT_CONTENT_PROVIDER`, else `--provider`. The admin console's "Content agent model" dropdown passes it;
a build started by an intake submission has no dropdown and uses that same default.

Facts the intake does not give (numbers, names, dates) are written as plausible samples and listed in a
`sample_content` flag for the reviewer. A content problem never takes down a running demo: it keeps its placeholders
and a flag says why (`content_agent_failed`, `content_placeholders_remaining`, `content_rejected_by_build`). The console
shows these flags under the demo link. `content-agent.log` in the job folder has every model step and tool call.

To run it again on a demo that is already built (for example to compare models on the same site):

```bash
python -m pipeline.content --job-dir <job dir> --provider anthropic --fresh   # --fresh resets every block to a placeholder first
```

SEO copy (`sites/<family>/content/seo.json`) is still the template's `[PLACEHOLDER]` scaffold until an SEO node exists.

### When the template's catalog changes

Adding a section type, a theme role or a block id changes the contract the agent is vendoring, so:

```bash
(cd ../../BUILD_TEMPLATE_REPO && npm run catalog:export && npm run schema:export)
cp ../../BUILD_TEMPLATE_REPO/lib/spec/{section-catalog.json,design-spec.schema.json} pipeline/template_spec/template/
cp ../../BUILD_TEMPLATE_REPO/lib/spec/theme-presets/*.json pipeline/template_spec/template/theme-presets/
BUILD_TEMPLATE_REPO=../../BUILD_TEMPLATE_REPO pytest      # the sync test must pass
```

Then update the type count in `tests/test_template_spec_catalog.py`, and if the new section renders an intake
feature, add the pair to `FEATURE_SECTIONS` in `pipeline/template_spec/validate.py` (the prompt's rule 7 and the
flag reconciliation both read it). Any layout rule the template adds (for example "non-home pages start with a
page-header") goes into the numbered rules in `pipeline/template_spec/prompt.py` with a test. Finally generate
the demo again; existing content for unchanged section ids survives `content:scaffold`, only new blocks
come back as placeholders.

## Setup

### Prerequisites

- Python 3.11+
- [uv](https://github.com/astral-sh/uv) (recommended) or pip
- [Doppler CLI](https://docs.doppler.com/docs/install-cli) for secret injection

### Install

```bash
cd agent

# Using uv (recommended)
uv venv
source .venv/bin/activate
uv pip install -e ".[dev]"

# Using pip
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

### Run tests

```bash
# Without secrets (unit tests only)
pytest

# With Doppler secrets injected
doppler run -- pytest
```

### Type-check

```bash
mypy pipeline/
```

### Override node config at runtime

```bash
export AGENT_CODE_GENERATION_MODEL_ID=claude-sonnet-4-6
export AGENT_CODE_GENERATION_TOKEN_BUDGET=120000
export AGENT_INTAKE_MAX_RETRIES=5
```

Or add them to your Doppler project under the `agent` config. Pattern: `AGENT_{STAGE_UPPER}_{FIELD_UPPER}`.
