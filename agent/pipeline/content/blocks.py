"""
The site's content.json as the Content Agent sees it: which values are still
placeholders, and whether a new value fits its block.

content.json (written by the template's `npm run content:scaffold`):

    {"site": {"name": str, "nav": [{"slug", "label"}]},
     "sections": {"<section id>": {"<block id>": value}}}

The value's shape follows the block's ``kind`` in design-spec.json. The
template rejects a wrong shape, a text over ``max_chars`` or an unknown block
at build time; ``check_value`` applies the same rules (plus a few of our own,
such as plain text and links that resolve) so a bad value goes back to the
model instead of failing the build.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

PLACEHOLDER_MARK = "[PLACEHOLDER]"

TEXT_KINDS = frozenset({"headline", "subhead", "body", "label"})
CTA_LABEL_MAX = 40
STAT_VALUE_MAX = 12
STAT_LABEL_MAX = 60
IMAGE_ALT_MAX = 160
ITEM_BODY_MAX = 400
ITEMS_MIN, ITEMS_MAX = 1, 8
SITE_NAME_MAX = 60
NAV_LABEL_MAX = 24

# What each kind's value looks like, for the prompt and for error messages.
SHAPES: Mapping[str, str] = {
    "headline": "a string",
    "subhead": "a string",
    "body": "a string",
    "label": "a string",
    "cta": f'{{"label": string up to {CTA_LABEL_MAX} chars, "href": link}}',
    "image": f'{{"alt": string up to {IMAGE_ALT_MAX} chars}} (the image file itself is kept)',
    "stat": f'{{"value": string up to {STAT_VALUE_MAX} chars such as "1,200" or "35+", "label": string up to {STAT_LABEL_MAX} chars}}',
    "items": f'a list of {ITEMS_MIN}-{ITEMS_MAX} objects {{"title": string, "body"?: string up to {ITEM_BODY_MAX} chars, "href"?: link}}',
}

_MARKUP = re.compile(r"<[a-zA-Z/][^>]*>|\*\*|__|^#{1,6}\s|\[[^\]]+\]\([^)]+\)", re.MULTILINE)
_EXTERNAL_LINK = re.compile(r"^(https://[^\s]+|mailto:[^\s@]+@[^\s@]+\.[^\s@]+|tel:\+?[0-9 ()\-.]{7,})$")


@dataclass(frozen=True)
class Block:
    section_id: str
    section_type: str
    page_slug: str
    block_id: str
    kind: str
    max_chars: Optional[int]
    source_fields: Tuple[str, ...]

    @property
    def key(self) -> str:
        return f"{self.section_id}/{self.block_id}"


def blocks_of(spec: Mapping[str, Any]) -> Iterator[Block]:
    """Every content block in the design spec, in page and section order."""
    for page in spec["pages"]:
        for section in page["sections"]:
            for block in section["content_blocks"]:
                yield Block(
                    section_id=section["id"],
                    section_type=section["type"],
                    page_slug=page["slug"],
                    block_id=block["id"],
                    kind=block["kind"],
                    max_chars=block.get("max_chars"),
                    source_fields=tuple(section.get("source_fields", ())),
                )


def page_slugs(spec: Mapping[str, Any]) -> List[str]:
    return [page["slug"] for page in spec["pages"]]


def has_placeholder(value: Any) -> bool:
    """True when any string inside the value still carries the scaffold's [PLACEHOLDER] mark."""
    if isinstance(value, str):
        return PLACEHOLDER_MARK in value
    if isinstance(value, Mapping):
        return any(has_placeholder(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(has_placeholder(v) for v in value)
    return False


def placeholder_keys(spec: Mapping[str, Any], content: Mapping[str, Any]) -> List[str]:
    """"<section id>/<block id>" of every block whose value is missing or still a placeholder,
    plus "site/name" when the site name is."""
    sections = content.get("sections", {})
    keys = [b.key for b in blocks_of(spec) if has_placeholder(sections.get(b.section_id, {}).get(b.block_id, PLACEHOLDER_MARK))]
    if has_placeholder(content.get("site", {}).get("name", PLACEHOLDER_MARK)):
        keys.insert(0, "site/name")
    return keys


def carried_over(content: Mapping[str, Any], other: Mapping[str, Any]) -> Dict[str, Any]:
    """Another theme family's content.json (``other``) with ``content``'s site name and nav and its value for
    every block the two share. The families use the same section and block ids (template_spec.variants), and a
    block only ``other`` has keeps its own value."""
    sections = content.get("sections", {})
    return {
        **other,
        "site": content["site"],
        "sections": {
            section_id: {block_id: sections.get(section_id, {}).get(block_id, value) for block_id, value in blocks.items()}
            for section_id, blocks in other["sections"].items()
        },
    }


def check_link(href: Any, slugs: Set[str]) -> Optional[str]:
    if not isinstance(href, str) or not href:
        return "href must be a non-empty string"
    if href == "#":
        return None
    if href.startswith("/"):
        path = href.split("#", 1)[0] or "/"
        return None if path in slugs else f"href {href!r} is not a page on this site (pages: {', '.join(sorted(slugs))})"
    if _EXTERNAL_LINK.match(href):
        return None
    return f'href {href!r} must be a page slug like "/about", "#", an https:// URL, mailto: or tel:'


def _check_text(value: Any, what: str, limit: Optional[int]) -> List[str]:
    if not isinstance(value, str) or not value.strip():
        return [f"{what} must be a non-empty string"]
    problems: List[str] = []
    if limit is not None and len(value) > limit:
        problems.append(f"{what} is {len(value)} chars, the limit is {limit}: shorten it")
    if PLACEHOLDER_MARK in value or "lorem ipsum" in value.lower():
        problems.append(f"{what} still contains placeholder text")
    if _MARKUP.search(value):
        problems.append(f"{what} must be plain text (no Markdown or HTML)")
    return problems


def _check_keys(value: Mapping[str, Any], what: str, required: Sequence[str], optional: Sequence[str] = ()) -> List[str]:
    problems = [f"{what} is missing {key!r}" for key in required if key not in value]
    extra = sorted(set(value) - set(required) - set(optional))
    if extra:
        problems.append(f"{what} has keys the template does not accept: {', '.join(extra)}")
    return problems


def check_value(block: Block, value: Any, current: Any, slugs: Set[str]) -> Tuple[Any, List[str]]:
    """The value to store and the problems with it (empty when it fits the block).

    ``current`` is the block's value now: an image keeps its file and takes only new alt text.
    """
    kind, what = block.kind, block.block_id
    if kind in TEXT_KINDS:
        return value, _check_text(value, what, block.max_chars)

    if kind == "cta":
        if not isinstance(value, Mapping):
            return value, [f"{what} must be {SHAPES['cta']}"]
        problems = _check_keys(value, what, ("label", "href"))
        problems += _check_text(value.get("label"), f"{what}.label", CTA_LABEL_MAX)
        link = check_link(value.get("href"), slugs)
        if link:
            problems.append(f"{what}.{link}")
        return {"label": value.get("label"), "href": value.get("href")}, problems

    if kind == "image":
        if isinstance(value, str):
            value = {"alt": value}
        if not isinstance(value, Mapping):
            return value, [f"{what} must be {SHAPES['image']}"]
        problems = _check_keys(value, what, ("alt",), ("src",))
        src = current.get("src") if isinstance(current, Mapping) else None
        if "src" in value and value["src"] != src:
            problems.append(f"{what}.src cannot change; send only alt")
        problems += _check_text(value.get("alt"), f"{what}.alt", IMAGE_ALT_MAX)
        return {"src": src or "/placeholder.svg", "alt": value.get("alt")}, problems

    if kind == "stat":
        if not isinstance(value, Mapping):
            return value, [f"{what} must be {SHAPES['stat']}"]
        problems = _check_keys(value, what, ("value", "label"))
        problems += _check_text(value.get("value"), f"{what}.value", STAT_VALUE_MAX)
        problems += _check_text(value.get("label"), f"{what}.label", STAT_LABEL_MAX)
        return {"value": value.get("value"), "label": value.get("label")}, problems

    if kind == "items":
        if not isinstance(value, list) or not ITEMS_MIN <= len(value) <= ITEMS_MAX:
            return value, [f"{what} must be {SHAPES['items']}"]
        problems = []
        items: List[Dict[str, Any]] = []
        for i, item in enumerate(value):
            label = f"{what}[{i}]"
            if not isinstance(item, Mapping):
                problems.append(f"{label} must be an object with a title")
                continue
            problems += _check_keys(item, label, ("title",), ("body", "href"))
            problems += _check_text(item.get("title"), f"{label}.title", block.max_chars)
            if "body" in item:
                problems += _check_text(item["body"], f"{label}.body", ITEM_BODY_MAX)
            if "href" in item:
                link = check_link(item["href"], slugs)
                if link:
                    problems.append(f"{label}.{link}")
            items.append({key: item[key] for key in ("title", "body", "href") if key in item})
        return items, problems

    return value, [f"{what} has kind {kind!r}, which the Content Agent does not know how to fill"]


_NUMBER = re.compile(r"\d[\d,.:]*")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_URL = re.compile(r"https?://[^\s\"']+")
# Sections whose items name real people: a name is a fact even with no digits in it.
_PEOPLE_SECTIONS = ("team",)


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def _norm(text: str) -> str:
    return text.lower().replace(",", "")


def unsupported_facts(block: Block, value: Any, intake_text: str) -> List[str]:
    """Facts in the value that the intake does not contain: numbers (counts, prices, dates, hours), emails,
    links, and people's names in team sections. The model's own "invented" mark is not trusted alone:
    a small local model happily writes "1,200 families served" and calls it supported."""
    source = _norm(intake_text)
    source_numbers = {_norm(n).rstrip(".:") for n in _NUMBER.findall(intake_text)}
    facts: List[str] = []
    for text in _strings(value):
        if text.startswith("/") or text == "#":  # a link to a page on this site
            continue
        for match in _URL.findall(text) + _EMAIL.findall(text):
            if _norm(match).rstrip(".") not in source and match not in facts:
                facts.append(match)
        for match in _NUMBER.findall(_EMAIL.sub("", _URL.sub("", text))):
            token = match.rstrip(".,:")
            if token and _norm(token) not in source_numbers and token not in facts:  # whole numbers, not digits inside "#2E7D32"
                facts.append(token)
    if block.kind == "items" and block.section_type.startswith(_PEOPLE_SECTIONS) and isinstance(value, list):
        facts += [str(item.get("title")) for item in value if isinstance(item, Mapping) and _norm(str(item.get("title"))) not in source]
    return facts


def check_site_name(name: Any) -> List[str]:
    return _check_text(name, "site name", SITE_NAME_MAX)


def check_nav_label(label: Any, slug: str) -> List[str]:
    return _check_text(label, f"nav label for {slug}", NAV_LABEL_MAX)
