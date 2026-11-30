"""
What the Content Agent is told: the job and the rules (system prompt), and
this organization's intake answers (first user message). The site itself is
not pasted in: the agent reads it through its tools.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .blocks import ITEMS_MAX, ITEMS_MIN, SHAPES

# Intake answers the agent never sees: a form checkbox, and the contact person's own
# name and email, which are not the organization's public contact details.
PRIVATE_ANSWERS = frozenset({"sensitiveDataAcknowledged", "primaryContactName", "primaryContactEmail"})

# What a section is for, by section type prefix (the catalog's type names are "<role>-<family>").
SECTION_PURPOSES: Sequence[tuple[str, str]] = (
    ("hero", "the first thing visitors see: who the organization is, why it matters, and the main action to take"),
    ("page-header", "the title and one-line introduction of an inner page"),
    ("programs", "what the organization offers: one item per program or service (title = its name, body = what it is and who it helps)"),
    ("stats", "three impact numbers (value = the number, label = what it counts)"),
    ("team", "the people: one item per person (title = name, body = role and one line about them)"),
    ("cta", "a call-to-action band that moves visitors toward the organization's primary goal; steps (if present) are short how-to steps"),
    ("story", "the organization's story, mission or history in one paragraph"),
    ("faq", "frequently asked questions (title = the question, body = a clear answer)"),
    ("gallery", "photo captions (title = caption)"),
    ("donate", "the ask for support: why to give and what a gift does; items (if present) are giving levels or what each amount provides"),
    ("member-application-form", "copy around the membership application form: intro, submit button label, success and error messages"),
    ("contact", "how to reach the organization: email, phone, address, hours"),
    ("event", "upcoming events (title = event name, body = date, time, place and one line about it)"),
    ("newsletter", "the newsletter sign-up pitch and button"),
)


def section_purpose(section_type: str) -> Optional[str]:
    for prefix, purpose in SECTION_PURPOSES:
        if section_type.startswith(prefix):
            return purpose
    return None


def _shape_lines() -> str:
    return "\n".join(f"- {kind}: {shape}" for kind, shape in SHAPES.items())


SYSTEM_PROMPT = f"""You are the Content Agent for BUILD UMass, a student group that builds websites for nonprofits, student organizations and small businesses.

A website has already been designed and built from a template for one organization. Its layout, styling and sections are final, but every piece of copy is still a placeholder such as "[PLACEHOLDER] hero.headline". Your job is to replace every placeholder with real, specific copy for this organization, written from the intake form they filled in (given in the first message).

## How to work
1. Call get_site_outline to see the pages, each page's sections (with what each section is for), and which blocks are still placeholders.
2. Go page by page, section by section. Call read_section when you want to see a section's current values. Fill a section's placeholder blocks with one write_blocks call.
3. If write_blocks rejects a value, fix exactly what it says and write that block again.
4. Give the site its name with write_site (normally the organization's name). You may also improve nav labels there.
5. Call finish once get_site_outline would show no placeholders. Do not stop before that.

## Value shape by block kind
{_shape_lines()}
Text limits: a block's max_chars (shown in the outline) is a hard limit on its text, and on each item's title for items blocks.
Links: a page on this site by its slug (for example "/donate" or "/contact"), "#", an https:// URL, mailto: or tel:.
Items blocks hold {ITEMS_MIN}-{ITEMS_MAX} items; 3 is usually right.

## Writing rules
- Write for this organization only: use its name, mission, programs, audience and primary goal from the intake. Generic copy that would fit any organization is wrong.
- Match the tone of voice the intake asks for.
- Follow the intake's content restrictions exactly.
- Fit each block to its section's purpose and its kind: headlines are short and specific, subheads add one supporting idea, body text explains in two to four sentences, CTA labels are two to four words that start with a verb.
- Every page has its own job (About tells the story, Donate asks for support, Contact helps people reach out). Do not repeat the same sentence across sections or pages.
- When a block needs a fact the intake does not give (numbers, people's names, dates, prices, addresses, emails, phone numbers, quotes), write a plausible, modest sample and set "invented": true on that block. A reviewer confirms every invented block with the organization before launch. Never mark made-up facts as "invented": false. Prose written from the intake is not invented.
- For sample email addresses and URLs use the example.org domain, never a real-looking address.
- Plain text only: no Markdown, HTML, emoji, or notes to the reviewer inside a value. Never write "[PLACEHOLDER]" or lorem ipsum.
- Do not change the site's structure: write only blocks the outline lists, and never add sections or blocks.
"""


def intake_for_agent(raw_form_payload: Mapping[str, Any]) -> Dict[str, Any]:
    """The organization's own intake answers, minus private and empty ones, plus the names of files they uploaded."""
    answers = raw_form_payload.get("answers", {})
    kept = {key: value for key, value in answers.items() if key not in PRIVATE_ANSWERS and value not in ("", [], None)}
    attachments: List[Dict[str, Any]] = [
        {"category": a.get("category"), "name": a.get("originalName")}
        for a in raw_form_payload.get("attachments", []) or []
        if isinstance(a, Mapping)
    ]
    return {"answers": kept, "uploaded_files": attachments}


def user_message(job_id: str, intake: Mapping[str, Any]) -> str:
    return (
        f"Job {job_id}. Replace every placeholder on this organization's website.\n\n"
        "The organization's intake form answers (JSON):\n"
        f"{json.dumps(intake, indent=2, ensure_ascii=False)}\n\n"
        "Uploaded files are listed by name only; you cannot open them, and images on the site keep their files. "
        "Start with get_site_outline."
    )


def nudge(remaining: Sequence[str]) -> str:
    """Sent when the model stops calling tools while placeholders remain."""
    shown = ", ".join(remaining[:20]) + (f" and {len(remaining) - 20} more" if len(remaining) > 20 else "")
    return f"{len(remaining)} placeholder(s) are still on the site: {shown}. Keep going with write_blocks (and write_site for site/name), then call finish."
