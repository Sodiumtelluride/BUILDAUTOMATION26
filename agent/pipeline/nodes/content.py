"""
CONTENT node: runs after CODE_GENERATION on the built demo and replaces its
placeholder copy with copy written from the intake (pipeline.content).

In the job folder:

    site/content/content.json   read, filled by the Content Agent, written back
    content-agent.log           one JSON line per model step and tool call
    content-build.log           output of the rebuild

The demo serves a production build, so new copy needs `npm run build` and a
server restart (same port when it frees up, so the demo URL stays the same).

The demo is already running when this node starts, so it never fails the run
for a content problem: the site keeps its placeholders and a flag says why.
- the model cannot be reached or errors        -> content_agent_failed
- placeholders remain when the agent stops     -> content_placeholders_remaining
- the agent wrote facts the intake lacks       -> sample_content (the reviewer confirms them)
- the template's build rejects the new copy    -> content_rejected_by_build (old copy restored)
Only a demo that no longer builds even with its old copy raises BuildError.
"""

from __future__ import annotations

import json
import socket
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence
from urllib.parse import urlparse

from pipeline.content.agent import MAX_STEPS, AgentResult, run_content_agent
from pipeline.content.blocks import placeholder_keys
from pipeline.content.models import content_model
from pipeline.content.prompt import intake_for_agent
from pipeline.contracts import validate_state_for_stage
from pipeline.nodes.code_generation import (
    BuildError,
    free_port,
    run_command,
    site_env,
    start_server,
    started_at,
    stop_previous_server,
    wait_until_up,
)
from pipeline.state import ContentOutput, PipelineState, StageEnum

FLAG_AGENT_FAILED = "content_agent_failed"
FLAG_REMAINING = "content_placeholders_remaining"
FLAG_SAMPLE = "sample_content"
FLAG_REJECTED = "content_rejected_by_build"

PORT_FREE_TIMEOUT_SECONDS = 10.0

# (site dir, job dir, current demo url) -> the url the rebuilt demo is served on. Raises BuildError.
Rebuild = Callable[[Path, Path, str], str]


def _port_in_use(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def rebuild_and_restart(site: Path, job_dir: Path, preview_url: str) -> str:
    """Stop the demo, `npm run build`, and serve it again, on the old port when it frees up in time."""
    env = site_env()
    log = job_dir / "content-build.log"
    log.write_text("")
    stop_previous_server(job_dir, site.name)
    run_command(["npm", "run", "build"], site, env, log)

    port = urlparse(preview_url).port
    deadline = time.monotonic() + PORT_FREE_TIMEOUT_SECONDS
    while port is not None and _port_in_use(port) and time.monotonic() < deadline:
        time.sleep(0.25)
    if port is None or _port_in_use(port):
        port = free_port()
    pid = start_server(site, port, env, job_dir / f"server-{site.name}.log")
    pid_file = job_dir / "server.pid"
    with pid_file.open("a") as out:
        out.write(f"{pid} {started_at(pid) or ''}|{site.name}\n")
    url = f"http://localhost:{port}"
    wait_until_up(url, pid)
    return url


def _keys(keys: Sequence[str], limit: int = 12) -> str:
    return ", ".join(keys[:limit]) + (f" and {len(keys) - limit} more" if len(keys) > limit else "")


def _flags(result: AgentResult) -> List[Dict[str, str]]:
    flags = []
    if result.invented:
        flags.append({"code": FLAG_SAMPLE, "detail": f"sample facts to confirm with the organization before launch: {_keys(result.invented)}"})
    if result.remaining:
        flags.append({"code": FLAG_REMAINING, "detail": f"{len(result.remaining)} block(s) still show placeholder text: {_keys(result.remaining)}"})
    return flags


async def run_content(
    state: PipelineState,
    job_dir: Path,
    provider: str = "ollama",
    model: Optional[Any] = None,
    rebuild: Rebuild = rebuild_and_restart,
    max_steps: int = MAX_STEPS,
) -> Dict[str, Any]:
    """Returns {"content_output": ...}. ``model`` overrides ``provider`` (tests pass a scripted one)."""
    validate_state_for_stage(StageEnum.CONTENT, state)
    assert state.design_output is not None and state.design_output.design_spec is not None
    built = state.code_generation_output
    if built is None or built.preview_url is None:
        raise ValueError("CONTENT runs on a built demo: code_generation_output has no preview_url")

    spec = state.design_output.design_spec
    site = Path(built.repo_url)
    content_path = site / "content" / "content.json"
    original_text = content_path.read_text()
    original: Dict[str, Any] = json.loads(original_text)
    label = f"{provider}:?"
    log_path = job_dir / "content-agent.log"
    log_path.write_text("")

    def unchanged(flags: List[Dict[str, str]], steps: int = 0, url: Optional[str] = None) -> Dict[str, Any]:
        return {
            "content_output": ContentOutput(
                page_copy=original,
                model=label,
                remaining=placeholder_keys(spec, original),
                flags=flags,
                steps=steps,
                preview_url=url if url != built.preview_url else None,
            )
        }

    try:
        if model is None:
            model, label = content_model(provider)
        else:
            label = f"{provider}:custom"
        result = await run_content_agent(
            model,
            spec=spec,
            content=original,
            intake=intake_for_agent(state.raw_form_payload),
            job_id=str(state.job_id),
            max_steps=max_steps,
            log_path=log_path,
        )
    except Exception as exc:  # an unreachable model must not take down a demo that is already running
        return unchanged([{"code": FLAG_AGENT_FAILED, "detail": f"{label}: {type(exc).__name__}: {exc}"}])

    url = built.preview_url
    if result.filled:
        content_path.write_text(json.dumps(result.content, indent=2, ensure_ascii=False) + "\n")
        try:
            url = rebuild(site, job_dir, built.preview_url)
        except BuildError as exc:
            content_path.write_text(original_text)
            restored = rebuild(site, job_dir, built.preview_url)  # the old copy built before; if it no longer does, the run fails
            flag = {"code": FLAG_REJECTED, "detail": f"{label}: the template rejected the new copy, so the demo keeps its placeholders. {exc}"}
            return unchanged([flag], result.steps, restored)

    return {
        "content_output": ContentOutput(
            page_copy=result.content,
            model=label,
            filled=result.filled,
            invented=result.invented,
            remaining=result.remaining,
            flags=_flags(result),
            steps=result.steps,
            preview_url=url if url != built.preview_url else None,
        )
    }


__all__: Sequence[str] = ("FLAG_AGENT_FAILED", "FLAG_REJECTED", "FLAG_REMAINING", "FLAG_SAMPLE", "rebuild_and_restart", "run_content")
