"""
The Content Agent: a model in a tool-calling loop that replaces the built
site's placeholder copy with copy written from the intake.

The model decides what to do; the loop only runs the tool it asks for and
returns the result. The tools work on an in-memory copy of content.json:

    get_site_outline   pages, sections (type, purpose, intake fields), blocks and which are placeholders
    read_section       one section's current values
    write_blocks       new values for blocks of one section; each is checked against its kind and limits
    write_site         the site name and nav labels
    finish             done; refused while placeholders remain

The loop ends when the model calls finish with nothing left, after
``max_steps`` model calls, or after the model stops calling tools
``MAX_IDLE`` times in a row. Whatever is still a placeholder then stays one
and is reported as remaining.

Any chat model with LangChain's ``bind_tools`` and ``ainvoke`` works (see
models.py for the local and Claude ones, mock.py for the scripted test model).
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol, Sequence

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from .blocks import (
    SHAPES,
    Block,
    blocks_of,
    check_nav_label,
    check_site_name,
    check_value,
    has_placeholder,
    unsupported_facts,
    page_slugs,
    placeholder_keys,
)
from .prompt import SYSTEM_PROMPT, nudge, section_purpose, user_message

MAX_STEPS = 40
MAX_IDLE = 3


class ChatModel(Protocol):
    async def ainvoke(self, messages: List[BaseMessage]) -> AIMessage: ...


class ToolCallingModel(Protocol):
    def bind_tools(self, tools: Sequence[Mapping[str, Any]]) -> Any: ...


def _tool(name: str, description: str, properties: Dict[str, Any], required: Sequence[str] = ()) -> Dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": list(required)},
        },
    }


TOOLS: List[Dict[str, Any]] = [
    _tool(
        "get_site_outline",
        "The website's pages in nav order; each page's sections with their type, purpose and the intake fields they draw on; "
        "each section's blocks with kind, max_chars and whether the block is still a placeholder. Also the site name and nav.",
        {},
    ),
    _tool(
        "read_section",
        "The current values of every block in one section.",
        {"section_id": {"type": "string", "description": "A section id from the outline, such as \"hero-1\"."}},
        ["section_id"],
    ),
    _tool(
        "write_blocks",
        "Set new values for blocks in one section. Each value must match its block's kind and limits; rejected blocks "
        "come back with the reason and keep their old value. Accepted blocks are saved.",
        {
            "section_id": {"type": "string"},
            "blocks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "block_id": {"type": "string", "description": "A block id from this section, such as \"hero.headline\"."},
                        "value": {"description": "The new value. Its shape depends on the block's kind: " + "; ".join(f"{k}: {v}" for k, v in SHAPES.items())},
                        "invented": {"type": "boolean", "description": "true when the value contains facts the intake does not give (numbers, names, dates, contact details, quotes)."},
                    },
                    "required": ["block_id", "value", "invented"],
                },
            },
        },
        ["section_id", "blocks"],
    ),
    _tool(
        "write_site",
        "Set the site name shown in the header and footer, and optionally relabel nav entries.",
        {
            "name": {"type": "string", "description": "The site name, normally the organization's name."},
            "nav": {
                "type": "array",
                "description": "Optional new labels for existing nav entries.",
                "items": {"type": "object", "properties": {"slug": {"type": "string"}, "label": {"type": "string"}}, "required": ["slug", "label"]},
            },
        },
    ),
    _tool(
        "finish",
        "Call when every placeholder is replaced. Refused while placeholders remain.",
        {"summary": {"type": "string", "description": "One or two sentences on what you wrote."}},
        ["summary"],
    ),
]


@dataclass
class AgentResult:
    content: Dict[str, Any]
    filled: List[str]
    invented: List[str]
    remaining: List[str]
    steps: int
    finished: bool
    summary: str = ""


@dataclass
class Workspace:
    """The tools' shared state: a copy of content.json and what the agent has done to it."""

    spec: Mapping[str, Any]
    content: Dict[str, Any]
    intake_text: str = ""
    """The intake answers as text: a fact in a written value that is not in here is a sample to confirm."""
    filled: Dict[str, bool] = field(default_factory=dict)  # key -> invented
    finished: bool = False
    summary: str = ""

    def __post_init__(self) -> None:
        self.content = copy.deepcopy(self.content)
        self.content.setdefault("site", {}).setdefault("nav", [])
        self.content.setdefault("sections", {})
        self.blocks: Dict[str, Dict[str, Block]] = {}
        for block in blocks_of(self.spec):
            self.blocks.setdefault(block.section_id, {})[block.block_id] = block
        self.slugs = set(page_slugs(self.spec))
        self.started_with = placeholder_keys(self.spec, self.content)

    def remaining(self) -> List[str]:
        return placeholder_keys(self.spec, self.content)

    def _value(self, block: Block) -> Any:
        return self.content["sections"].get(block.section_id, {}).get(block.block_id)

    # -- tools ---------------------------------------------------------------

    def get_site_outline(self) -> Dict[str, Any]:
        site = self.content["site"]
        labels = {entry.get("slug"): entry.get("label") for entry in site.get("nav", [])}
        pages = []
        for page in self.spec["pages"]:
            sections = []
            for section in page["sections"]:
                blocks = []
                for block in self.blocks.get(section["id"], {}).values():
                    entry: Dict[str, Any] = {"id": block.block_id, "kind": block.kind}
                    if block.max_chars is not None:
                        entry["max_chars"] = block.max_chars
                    entry["placeholder"] = has_placeholder(self._value(block) if self._value(block) is not None else "[PLACEHOLDER]")
                    blocks.append(entry)
                sections.append(
                    {
                        "id": section["id"],
                        "type": section["type"],
                        "purpose": section_purpose(section["type"]),
                        "intake_fields": section.get("source_fields", []),
                        "blocks": blocks,
                    }
                )
            pages.append({"slug": page["slug"], "nav_label": labels.get(page["slug"]), "sections": sections})
        remaining = self.remaining()
        return {
            "site_name": site.get("name"),
            "site_name_is_placeholder": "site/name" in remaining,
            "pages": pages,
            "placeholders_remaining": len(remaining),
        }

    def read_section(self, section_id: str) -> Dict[str, Any]:
        if section_id not in self.blocks:
            return {"error": f"no section {section_id!r}; ids: {', '.join(self.blocks)}"}
        return {
            "section_id": section_id,
            "values": {block_id: self._value(block) for block_id, block in self.blocks[section_id].items()},
        }

    def write_blocks(self, section_id: str, blocks: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        if section_id not in self.blocks:
            return {"error": f"no section {section_id!r}; ids: {', '.join(self.blocks)}"}
        written: List[str] = []
        rejected: List[Dict[str, Any]] = []
        for entry in blocks:
            block_id = entry.get("block_id") if isinstance(entry, Mapping) else None
            block = self.blocks[section_id].get(block_id) if isinstance(block_id, str) else None
            if block is None:
                rejected.append({"block_id": block_id, "problems": [f"no block {block_id!r} in {section_id}; ids: {', '.join(self.blocks[section_id])}"]})
                continue
            value, problems = check_value(block, entry.get("value"), self._value(block), self.slugs)
            if problems:
                rejected.append({"block_id": block_id, "problems": problems})
                continue
            self.content["sections"].setdefault(section_id, {})[block.block_id] = value
            # invented when the model says so or the code finds facts the intake lacks (models under-report)
            self.filled[block.key] = bool(entry.get("invented", False)) or bool(unsupported_facts(block, value, self.intake_text))
            written.append(block.block_id)
        return {"written": written, "rejected": rejected, "placeholders_remaining": len(self.remaining())}

    def write_site(self, name: Optional[str] = None, nav: Optional[Sequence[Mapping[str, Any]]] = None) -> Dict[str, Any]:
        problems: List[str] = []
        site = self.content["site"]
        if name is not None:
            name_problems = check_site_name(name)
            if name_problems:
                problems += name_problems
            else:
                site["name"] = name
                self.filled["site/name"] = False
        for entry in nav or []:
            slug, label = entry.get("slug"), entry.get("label")
            target = next((e for e in site["nav"] if e.get("slug") == slug), None)
            if target is None:
                problems.append(f"no nav entry for {slug!r}; slugs: {', '.join(e.get('slug', '') for e in site['nav'])}")
                continue
            label_problems = check_nav_label(label, str(slug))
            if label_problems:
                problems += label_problems
            else:
                target["label"] = label
        return {"ok": not problems, "problems": problems, "site_name": site.get("name"), "nav": site["nav"]}

    def finish(self, summary: str = "") -> Dict[str, Any]:
        remaining = self.remaining()
        if remaining:
            return {"ok": False, "error": nudge(remaining)}
        self.finished, self.summary = True, summary
        return {"ok": True}

    def call(self, name: str, args: Mapping[str, Any]) -> Dict[str, Any]:
        tools: Dict[str, Callable[..., Dict[str, Any]]] = {
            "get_site_outline": self.get_site_outline,
            "read_section": self.read_section,
            "write_blocks": self.write_blocks,
            "write_site": self.write_site,
            "finish": self.finish,
        }
        if name not in tools:
            return {"error": f"unknown tool {name!r}; tools: {', '.join(tools)}"}
        try:
            return tools[name](**dict(args))
        except TypeError as exc:  # missing or unexpected arguments
            return {"error": f"bad arguments for {name}: {exc}"}

    def result(self, steps: int) -> AgentResult:
        remaining = self.remaining()
        filled = [key for key in self.started_with if key not in remaining]
        return AgentResult(
            content=self.content,
            filled=filled,
            invented=[key for key in filled if self.filled.get(key)],
            remaining=remaining,
            steps=steps,
            finished=self.finished,
            summary=self.summary,
        )


def _log(log_path: Optional[Path], event: Dict[str, Any]) -> None:
    if log_path is not None:
        with log_path.open("a") as out:
            out.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")


async def run_content_agent(
    model: ToolCallingModel,
    *,
    spec: Mapping[str, Any],
    content: Mapping[str, Any],
    intake: Mapping[str, Any],
    job_id: str,
    max_steps: int = MAX_STEPS,
    log_path: Optional[Path] = None,
) -> AgentResult:
    """Runs the loop on a copy of ``content``; the caller decides whether to save the result."""
    workspace = Workspace(spec=spec, content=dict(content), intake_text=json.dumps(intake, ensure_ascii=False))
    if not workspace.started_with:
        return workspace.result(steps=0)

    bound: ChatModel = model.bind_tools(TOOLS)
    messages: List[BaseMessage] = [SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=user_message(job_id, intake))]
    steps = idle = 0
    while steps < max_steps and not workspace.finished:
        steps += 1
        reply = await bound.ainvoke(messages)
        messages.append(reply)
        calls = list(reply.tool_calls)
        _log(log_path, {"step": steps, "said": reply.content, "tool_calls": calls})

        for bad in reply.invalid_tool_calls:  # arguments that were not valid JSON
            if bad.get("id"):
                messages.append(ToolMessage(content=json.dumps({"error": f"could not parse the arguments: {bad.get('error')}"}), tool_call_id=bad["id"]))
        if not calls:
            if not workspace.remaining():
                workspace.finished = True
                break
            idle += 1
            if idle >= MAX_IDLE:
                break
            messages.append(HumanMessage(content=nudge(workspace.remaining())))
            continue

        idle = 0
        for i, call in enumerate(calls):
            outcome = workspace.call(call["name"], call.get("args") or {})
            _log(log_path, {"step": steps, "tool": call["name"], "result": outcome})
            messages.append(ToolMessage(content=json.dumps(outcome, ensure_ascii=False), tool_call_id=call.get("id") or f"call-{steps}-{i}"))

    result = workspace.result(steps)
    _log(log_path, {"done": True, "steps": steps, "finished": result.finished, "filled": len(result.filled), "remaining": result.remaining})
    return result


__all__: Sequence[str] = ("AgentResult", "MAX_STEPS", "TOOLS", "Workspace", "run_content_agent")
