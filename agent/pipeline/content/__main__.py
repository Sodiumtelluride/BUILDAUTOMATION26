"""
Run the Content Agent again on a demo that pipeline.run already built:

    python -m pipeline.content --job-dir <dir> [--provider ollama|anthropic|mock] [--fresh]

Reads <dir>/state.json, fills whatever is still a placeholder in
<dir>/site/content/content.json, rebuilds and restarts the demo, then updates
state.json and result.json (so the admin console shows the new flags).
--fresh first puts every block back to a placeholder (the template's
`npm run content:scaffold`), which is how to compare models on the same site.

Exit codes: 0 done, 1 failed, 2 usage.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path
from typing import Sequence

from pipeline.content.models import CONTENT_PROVIDERS
from pipeline.nodes.code_generation import BuildError, run_command, site_env
from pipeline.nodes.content import run_content
from pipeline.run import outcome, write_result
from pipeline.state import PipelineState


def main(argv: Sequence[str]) -> int:
    p = argparse.ArgumentParser(prog="python -m pipeline.content", description=__doc__.split("\n\n")[1] if __doc__ else None)
    p.add_argument("--job-dir", required=True, type=Path)
    p.add_argument(
        "--provider",
        choices=list(CONTENT_PROVIDERS),
        default=os.environ.get("AGENT_CONTENT_PROVIDER") or os.environ.get("AGENT_PROVIDER") or "ollama",
    )
    p.add_argument("--fresh", action="store_true", help="reset every block to a placeholder first")
    args = p.parse_args(argv)

    job_dir: Path = args.job_dir.resolve()
    try:
        state = PipelineState.model_validate_json((job_dir / "state.json").read_text())
    except (OSError, ValueError) as exc:
        print(f"cannot read {job_dir / 'state.json'} (run pipeline.run first): {exc}", file=sys.stderr)
        return 2
    built = state.code_generation_output
    if built is None:
        print(f"{job_dir} has no built demo (code_generation_output is empty)", file=sys.stderr)
        return 2

    try:
        if args.fresh:
            site = Path(built.repo_url)
            (site / "content" / "content.json").unlink(missing_ok=True)
            run_command(["npm", "run", "content:scaffold"], site, site_env(), job_dir / "content-build.log")
        update = asyncio.run(run_content(state, job_dir, provider=args.provider))
    except (BuildError, ValueError, OSError) as exc:
        print(f"content agent failed: {exc}", file=sys.stderr)
        return 1

    final = state.model_copy(update=update)
    (job_dir / "state.json").write_text(final.model_dump_json(indent=2) + "\n")
    content = final.content_output
    assert content is not None
    print(
        f"{content.model}: filled {len(content.filled)} block(s) in {content.steps} step(s); "
        f"{len(content.invented)} with sample facts, {len(content.remaining)} still placeholders",
        file=sys.stderr,
    )
    write_result(job_dir, outcome(final))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
