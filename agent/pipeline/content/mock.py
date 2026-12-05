"""
A scripted stand-in for a chat model, so the Content Agent's real tool loop runs
with no network: it reads the outline, writes every placeholder block with
simple copy built from the organization's name, names the site, and finishes.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Mapping, Sequence

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

_ORG = re.compile(r'"organizationName":\s*"([^"]+)"')


def _fit(text: str, limit: Any) -> str:
    return text[: int(limit)].rstrip() if isinstance(limit, int) else text


def mock_value(org: str, block: Mapping[str, Any]) -> Any:
    kind, block_id, limit = block["kind"], block["id"], block.get("max_chars")
    words = block_id.split(".")[-1].replace("_", " ")
    if kind in ("headline", "subhead", "body", "label"):
        return _fit(f"{org} {words}", limit)
    if kind == "cta":
        return {"label": "Learn more", "href": "/"}
    if kind == "image":
        return {"alt": f"{org} {words}"}
    if kind == "stat":
        return {"value": "100+", "label": f"{words} sample"}
    if kind == "items":
        return [{"title": _fit(f"{org} {words} {n}", limit), "body": f"Sample {words} {n} for {org}."} for n in (1, 2, 3)]
    raise ValueError(f"unknown kind {kind!r}")


class MockContentModel:
    def bind_tools(self, tools: Sequence[Mapping[str, Any]]) -> "MockContentModel":
        return self

    async def ainvoke(self, messages: List[BaseMessage]) -> AIMessage:
        replies = sum(isinstance(m, AIMessage) for m in messages)
        if replies == 0:
            return AIMessage(content="", tool_calls=[{"name": "get_site_outline", "args": {}, "id": "mock-0"}])
        if replies == 1:
            first_user = next(str(m.content) for m in messages if isinstance(m, HumanMessage))
            match = _ORG.search(first_user)
            org = match.group(1) if match else "Our organization"
            outline = json.loads(str(next(m.content for m in messages if isinstance(m, ToolMessage))))
            calls: List[Dict[str, Any]] = [{"name": "write_site", "args": {"name": _fit(org, 60)}, "id": "mock-site"}]
            for page in outline["pages"]:
                for section in page["sections"]:
                    blocks = [
                        {"block_id": b["id"], "value": mock_value(org, b), "invented": b["kind"] in ("stat", "items")}
                        for b in section["blocks"]
                        if b["placeholder"]
                    ]
                    if blocks:
                        calls.append({"name": "write_blocks", "args": {"section_id": section["id"], "blocks": blocks}, "id": f"mock-{section['id']}"})
            return AIMessage(content="", tool_calls=calls)
        return AIMessage(content="", tool_calls=[{"name": "finish", "args": {"summary": "Scripted copy for every block."}, "id": f"mock-finish-{replies}"}])
