"""The Content Agent: block rules, the tool loop with scripted models, the CONTENT node, and its wiring into the run and CLI."""

from __future__ import annotations

import copy
import json
import pathlib
import uuid
from functools import partial
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import pytest
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from pipeline import run as run_module
from pipeline.content import __main__ as content_cli
from pipeline.content.agent import MAX_IDLE, Workspace, run_content_agent
from pipeline.content.blocks import Block, check_value, placeholder_keys, unsupported_facts
from pipeline.content.mock import MockContentModel
from pipeline.content.models import content_model
from pipeline.content.prompt import intake_for_agent, user_message
from pipeline.nodes import content as content_node
from pipeline.nodes.code_generation import BuildError
from pipeline.state import CodeGenerationOutput, DesignOutput, IntakeOutput, PipelineState
from pipeline.template_spec.variants import spec_in_family

FIX = pathlib.Path(__file__).parent / "fixtures"
RAW: Dict[str, Any] = json.loads((FIX / "intake_answers_complete.json").read_text())
SPEC: Dict[str, Any] = json.loads((FIX / "template_design_spec_valid.json").read_text())
REPLY: Dict[str, Any] = json.loads((FIX / "template_design_reply_valid.json").read_text())
SLUGS = {page["slug"] for page in SPEC["pages"]}
INTAKE = intake_for_agent(RAW)


def scaffold(spec: Dict[str, Any]) -> Dict[str, Any]:
    """What the template's `npm run content:scaffold` writes (scripts/scaffold-content.mjs)."""

    def ph(text: str, limit: Optional[int] = None) -> str:
        value = f"[PLACEHOLDER] {text}"
        return value[:limit] if limit is not None and len(value) > limit else value

    def value(block: Dict[str, Any]) -> Any:
        kind, block_id, limit = block["kind"], block["id"], block.get("max_chars")
        if kind in ("headline", "subhead", "body", "label"):
            return ph(block_id, limit)
        return {
            "cta": {"label": ph(block_id), "href": "#"},
            "image": {"src": "/placeholder.svg", "alt": ph(block_id)},
            "stat": {"value": "00", "label": ph(block_id)},
            "items": [{"title": ph(f"{block_id} {n}", limit), "body": ph(f"{block_id} body {n}")} for n in (1, 2)],
        }[kind]

    return {
        "site": {"name": ph("site name"), "nav": [{"slug": p["slug"], "label": p["slug"].strip("/").title() or "Home"} for p in spec["pages"]]},
        "sections": {s["id"]: {b["id"]: value(b) for b in s["content_blocks"]} for p in spec["pages"] for s in p["sections"]},
    }


def block(kind: str, max_chars: Optional[int] = None) -> Block:
    return Block("s-1", "hero-bold", "/", f"x.{kind}", kind, max_chars, ())


class ScriptedModel:
    """Replies from a list (or a function of the conversation); records what it was sent."""

    def __init__(self, replies: Sequence[Any]) -> None:
        self.replies = list(replies)
        self.seen: List[List[BaseMessage]] = []

    def bind_tools(self, tools: Sequence[Any]) -> "ScriptedModel":
        self.tools = tools
        return self

    async def ainvoke(self, messages: List[BaseMessage]) -> AIMessage:
        self.seen.append(list(messages))
        reply = self.replies.pop(0) if self.replies else AIMessage(content="I am done.")
        return reply(messages) if callable(reply) else reply


def call(name: str, args: Dict[str, Any], id: str = "c1") -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": id}])


# -- block rules --------------------------------------------------------------


def test_text_blocks_respect_max_chars_and_plain_text() -> None:
    assert check_value(block("headline", 20), "Feed every neighbor", None, SLUGS)[1] == []
    assert "limit is 20" in check_value(block("headline", 20), "x" * 21, None, SLUGS)[1][0]
    assert any("plain text" in p for p in check_value(block("body"), "We **love** food", None, SLUGS)[1])
    assert any("placeholder" in p for p in check_value(block("body"), "[PLACEHOLDER] body", None, SLUGS)[1])
    assert check_value(block("body"), "", None, SLUGS)[1]


def test_cta_links_must_resolve() -> None:
    ok = {"label": "Give today", "href": "/donate"}
    assert check_value(block("cta"), ok, None, SLUGS) == (ok, [])
    for href in ("/donate#monthly", "#", "https://example.org/give", "mailto:hello@example.org", "tel:+1 413 555 0100"):
        assert check_value(block("cta"), {"label": "Go", "href": href}, None, SLUGS)[1] == [], href
    for href in ("/nowhere", "javascript:alert(1)", "http://insecure.example.org", ""):
        assert check_value(block("cta"), {"label": "Go", "href": href}, None, SLUGS)[1], href
    assert any("does not accept" in p for p in check_value(block("cta"), {**ok, "style": "big"}, None, SLUGS)[1])


def test_image_keeps_its_file_and_takes_alt_text() -> None:
    current = {"src": "/hero.jpg", "alt": "[PLACEHOLDER] hero.image"}
    assert check_value(block("image"), {"alt": "Volunteers sorting produce"}, current, SLUGS) == ({"src": "/hero.jpg", "alt": "Volunteers sorting produce"}, [])
    assert check_value(block("image"), "Volunteers sorting produce", current, SLUGS)[1] == []
    assert any("cannot change" in p for p in check_value(block("image"), {"src": "/other.jpg", "alt": "x"}, current, SLUGS)[1])


def test_stat_and_items_shapes() -> None:
    assert check_value(block("stat"), {"value": "12,000", "label": "meals served each month"}, None, SLUGS)[1] == []
    assert check_value(block("stat"), {"value": "12,000 meals served monthly", "label": "meals"}, None, SLUGS)[1]
    items = [{"title": "Mobile pantry", "body": "Fresh food to rural towns.", "href": "/about"}, {"title": "Volunteer"}]
    assert check_value(block("items", 30), items, None, SLUGS) == (items, [])
    assert check_value(block("items", 30), [], None, SLUGS)[1]
    assert check_value(block("items", 30), [{"title": "x" * 31}], None, SLUGS)[1]
    assert check_value(block("items", 30), [{"title": "ok", "image": "/a.png"}], None, SLUGS)[1]


def test_placeholder_keys_find_scaffold_values_and_the_site_name() -> None:
    content = scaffold(SPEC)
    keys = placeholder_keys(SPEC, content)
    assert keys[0] == "site/name"
    assert len(keys) == 1 + sum(len(s["content_blocks"]) for p in SPEC["pages"] for s in p["sections"])
    content["site"]["name"] = "Pioneer Valley Food Bank"
    content["sections"]["hero-1"]["hero.headline"] = "Food for every neighbor"
    assert "site/name" not in placeholder_keys(SPEC, content) and "hero-1/hero.headline" not in placeholder_keys(SPEC, content)


def test_the_agent_never_sees_the_contact_persons_details() -> None:
    assert "primaryContactEmail" not in INTAKE["answers"] and "primaryContactName" not in INTAKE["answers"]
    assert INTAKE["answers"]["organizationName"] == "Pioneer Valley Food Bank"
    assert "maria@pvfoodbank.org" not in user_message("job", INTAKE)
    assert INTAKE["uploaded_files"] == [{"category": a["category"], "name": a["originalName"]} for a in RAW["attachments"]]


# -- the tool loop --------------------------------------------------------------


async def test_the_mock_model_fills_every_placeholder_through_the_tools() -> None:
    result = await run_content_agent(MockContentModel(), spec=SPEC, content=scaffold(SPEC), intake=INTAKE, job_id="j")
    assert result.finished and result.remaining == [] and result.steps == 3
    assert result.content["site"]["name"] == "Pioneer Valley Food Bank"
    assert "hero-1/hero.headline" in result.filled
    kinds = {f"{s['id']}/{b['id']}": b["kind"] for p in SPEC["pages"] for s in p["sections"] for b in s["content_blocks"]}
    assert result.invented and all(kinds[key] in ("stat", "items") for key in result.invented)


async def test_a_rejected_value_goes_back_to_the_model_which_fixes_it() -> None:
    filled = await run_content_agent(MockContentModel(), spec=SPEC, content=scaffold(SPEC), intake=INTAKE, job_id="j")
    content = copy.deepcopy(filled.content)
    content["sections"]["hero-1"]["hero.headline"] = "[PLACEHOLDER] hero.headline"

    model = ScriptedModel(
        [
            call("write_blocks", {"section_id": "hero-1", "blocks": [{"block_id": "hero.headline", "value": "F" * 200, "invented": False}]}, "a"),
            call("write_blocks", {"section_id": "hero-1", "blocks": [{"block_id": "hero.headline", "value": "Food for every neighbor", "invented": False}]}, "b"),
            call("finish", {"summary": "done"}, "c"),
        ]
    )
    result = await run_content_agent(model, spec=SPEC, content=content, intake=INTAKE, job_id="j")
    rejection = json.loads(str(model.seen[1][-1].content))
    assert rejection["written"] == [] and "limit is 80" in rejection["rejected"][0]["problems"][0]
    assert result.finished and result.content["sections"]["hero-1"]["hero.headline"] == "Food for every neighbor"
    assert result.filled == ["hero-1/hero.headline"] and result.invented == []


async def test_finish_is_refused_while_placeholders_remain() -> None:
    model = ScriptedModel([call("finish", {"summary": "all done"})])
    result = await run_content_agent(model, spec=SPEC, content=scaffold(SPEC), intake=INTAKE, job_id="j", max_steps=2)
    refusal = json.loads(str(model.seen[1][-1].content))
    assert refusal["ok"] is False and "placeholder" in refusal["error"]
    assert not result.finished and len(result.remaining) > 0


async def test_a_model_that_stops_calling_tools_is_nudged_then_given_up_on() -> None:
    model = ScriptedModel([])  # always answers in prose
    result = await run_content_agent(model, spec=SPEC, content=scaffold(SPEC), intake=INTAKE, job_id="j")
    assert result.steps == MAX_IDLE and not result.finished and result.filled == []
    assert "still on the site" in str(model.seen[1][-1].content)


async def test_unknown_tools_and_bad_arguments_are_reported_not_raised() -> None:
    workspace = Workspace(spec=SPEC, content=scaffold(SPEC))
    assert "unknown tool" in workspace.call("delete_site", {})["error"]
    assert "bad arguments" in workspace.call("read_section", {"wrong": 1})["error"]
    assert "no section" in workspace.call("write_blocks", {"section_id": "nope", "blocks": []})["error"]
    assert "no block" in workspace.call("write_blocks", {"section_id": "hero-1", "blocks": [{"block_id": "nope", "value": "x", "invented": False}]})["rejected"][0]["problems"][0]


async def test_nothing_to_do_makes_no_model_call() -> None:
    filled = await run_content_agent(MockContentModel(), spec=SPEC, content=scaffold(SPEC), intake=INTAKE, job_id="j")
    model = ScriptedModel([])
    again = await run_content_agent(model, spec=SPEC, content=filled.content, intake=INTAKE, job_id="j")
    assert again.steps == 0 and model.seen == []


def test_the_model_factory_knows_each_provider() -> None:
    assert content_model("mock")[1] == "mock:scripted"
    with pytest.raises(ValueError):
        content_model("gpt")


# -- the CONTENT node -------------------------------------------------------------


def _state(site: pathlib.Path) -> PipelineState:
    return PipelineState(
        job_id=uuid.uuid4(),
        org_id=uuid.uuid4(),
        raw_form_payload=copy.deepcopy(RAW),
        intake_output=IntakeOutput(project_spec={}),
        design_output=DesignOutput(page_map={}, design_spec=SPEC),
        code_generation_output=CodeGenerationOutput(repo_url=str(site), preview_url="http://localhost:4321", template_commit="abc"),
    )


def _site(tmp_path: pathlib.Path) -> pathlib.Path:
    site = tmp_path / "site"
    (site / "content").mkdir(parents=True)
    (site / "content" / "content.json").write_text(json.dumps(scaffold(SPEC)))
    return site


def _rebuilds(calls: List[str], fail_first: bool = False) -> Callable[[pathlib.Path, pathlib.Path, str], str]:
    def rebuild(site: pathlib.Path, job_dir: pathlib.Path, url: str) -> str:
        calls.append((site / "content" / "content.json").read_text())
        if fail_first and len(calls) == 1:
            raise BuildError("next build: content.json invalid")
        return url

    return rebuild


async def test_the_node_writes_the_copy_rebuilds_and_flags_sample_facts(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path)
    calls: List[str] = []
    out = (await content_node.run_content(_state(site), tmp_path, provider="mock", rebuild=_rebuilds(calls)))["content_output"]
    saved = json.loads((site / "content" / "content.json").read_text())
    assert saved == out.page_copy and saved["site"]["name"] == "Pioneer Valley Food Bank" and len(calls) == 1
    assert out.model == "mock:scripted" and out.remaining == [] and out.preview_url is None
    assert [f["code"] for f in out.flags] == [content_node.FLAG_SAMPLE]
    assert (tmp_path / "content-agent.log").read_text().count("\n") > 3


async def test_copy_the_build_rejects_is_rolled_back(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path)
    calls: List[str] = []
    before = (site / "content" / "content.json").read_text()
    out = (await content_node.run_content(_state(site), tmp_path, provider="mock", rebuild=_rebuilds(calls, fail_first=True)))["content_output"]
    assert (site / "content" / "content.json").read_text() == before and len(calls) == 2
    assert [f["code"] for f in out.flags] == [content_node.FLAG_REJECTED] and out.filled == [] and out.remaining


async def test_an_unreachable_model_leaves_the_demo_as_it_was(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    site = _site(tmp_path)
    calls: List[str] = []
    before = (site / "content" / "content.json").read_text()

    def unreachable(provider: str) -> Any:
        raise ConnectionError("could not reach Ollama at http://localhost:11434")

    monkeypatch.setattr(content_node, "content_model", unreachable)
    out = (await content_node.run_content(_state(site), tmp_path, provider="ollama", rebuild=_rebuilds(calls)))["content_output"]
    assert calls == [] and (site / "content" / "content.json").read_text() == before
    assert out.flags[0]["code"] == content_node.FLAG_AGENT_FAILED and "could not reach Ollama" in out.flags[0]["detail"]


# -- the CONTENT node: the other theme families ----------------------------------

URLS = {"classic": "http://localhost:4320", "bold": "http://localhost:4321"}


def _two_families(tmp_path: pathlib.Path) -> Tuple[PipelineState, Dict[str, Any], Dict[str, pathlib.Path]]:
    """A job built in bold (the spec's own family) and classic, whose hero has no eyebrow block."""
    spec = copy.deepcopy(SPEC)
    spec["pages"][0]["sections"][0]["content_blocks"].append({"id": "hero.eyebrow", "kind": "label", "max_chars": 40})
    classic = spec_in_family(spec, "classic")
    sites = {family: tmp_path / "sites" / family for family in URLS}
    for family, family_spec in (("bold", spec), ("classic", classic)):
        (sites[family] / "content").mkdir(parents=True)
        (sites[family] / "content" / "content.json").write_text(json.dumps(scaffold(family_spec)))
    built = CodeGenerationOutput(repo_url=str(sites["bold"]), preview_url=URLS["bold"], preview_variants=URLS, template_commit="abc")
    state = _state(sites["bold"]).model_copy(update={"design_output": DesignOutput(page_map={}, design_spec=spec), "code_generation_output": built})
    return state, classic, sites


def _saved(site: pathlib.Path) -> Dict[str, Any]:
    saved: Dict[str, Any] = json.loads((site / "content" / "content.json").read_text())
    return saved


async def test_the_copy_is_carried_into_every_other_family(tmp_path: pathlib.Path) -> None:
    state, classic_spec, sites = _two_families(tmp_path)
    rebuilt: List[Tuple[str, str]] = []

    def rebuild(site: pathlib.Path, job_dir: pathlib.Path, url: str) -> str:
        rebuilt.append((site.name, url))
        return "http://localhost:5000" if site.name == "classic" else url  # classic's old port did not free up

    out = (await content_node.run_content(state, tmp_path, provider="mock", rebuild=rebuild))["content_output"]
    bold, classic = _saved(sites["bold"]), _saved(sites["classic"])
    assert rebuilt == [("bold", URLS["bold"]), ("classic", URLS["classic"])]
    assert placeholder_keys(classic_spec, classic) == [] and classic["site"] == bold["site"]
    assert classic["sections"]["hero-1"]["hero.headline"] == bold["sections"]["hero-1"]["hero.headline"]
    assert "hero.eyebrow" in bold["sections"]["hero-1"] and "hero.eyebrow" not in classic["sections"]["hero-1"]
    assert out.preview_url is None and out.preview_variants == {"classic": "http://localhost:5000"}
    result = run_module.outcome(state.model_copy(update={"content_output": out}))
    assert result["variants"] == [{"family": "classic", "url": "http://localhost:5000"}, {"family": "bold", "url": URLS["bold"]}]


async def test_a_family_whose_build_rejects_the_copy_keeps_its_placeholders(tmp_path: pathlib.Path) -> None:
    state, classic_spec, sites = _two_families(tmp_path)
    before = (sites["classic"] / "content" / "content.json").read_text()
    rebuilt: List[str] = []

    def rebuild(site: pathlib.Path, job_dir: pathlib.Path, url: str) -> str:
        rebuilt.append(site.name)
        if rebuilt == ["bold", "classic"]:
            raise BuildError("next build: content.json invalid")
        return url

    out = (await content_node.run_content(state, tmp_path, provider="mock", rebuild=rebuild))["content_output"]
    assert rebuilt == ["bold", "classic", "classic"] and (sites["classic"] / "content" / "content.json").read_text() == before
    assert out.filled and out.remaining == [] and _saved(sites["bold"]) == out.page_copy
    rejected = [f for f in out.flags if f["code"] == content_node.FLAG_REJECTED]
    assert len(rejected) == 1 and "classic" in rejected[0]["detail"]


async def test_a_rerun_with_nothing_left_to_write_still_brings_the_other_families_up_to_date(tmp_path: pathlib.Path) -> None:
    state, classic_spec, sites = _two_families(tmp_path)
    await content_node.run_content(state, tmp_path, provider="mock", rebuild=lambda site, job_dir, url: url)
    (sites["classic"] / "content" / "content.json").write_text(json.dumps(scaffold(classic_spec)))  # as a run before this change left it
    rebuilt: List[str] = []

    def rebuild(site: pathlib.Path, job_dir: pathlib.Path, url: str) -> str:
        rebuilt.append(site.name)
        return url

    out = (await content_node.run_content(state, tmp_path, provider="mock", rebuild=rebuild))["content_output"]
    assert out.filled == [] and rebuilt == ["classic"] and placeholder_keys(classic_spec, _saved(sites["classic"])) == []
    await content_node.run_content(state, tmp_path, provider="mock", rebuild=rebuild)
    assert rebuilt == ["classic"]  # nothing changed, nothing rebuilt


# -- wiring: pipeline.run and the CLI ------------------------------------------


def _patch_run(monkeypatch: pytest.MonkeyPatch, site: pathlib.Path, calls: List[str]) -> None:
    async def provide(system: str, user: str) -> str:
        return json.dumps(REPLY)

    def build(state: PipelineState, job_dir: pathlib.Path, template_source: str) -> Dict[str, Any]:
        return {"code_generation_output": CodeGenerationOutput(repo_url=str(site), preview_url="http://localhost:4321", template_commit="abc")}

    monkeypatch.setattr(run_module, "provider_named", lambda name: provide)
    monkeypatch.setattr(run_module, "run_code_generation", build)
    monkeypatch.setattr(run_module, "run_content", partial(content_node.run_content, rebuild=_rebuilds(calls)))


def test_a_run_ends_with_the_content_agent_and_reports_its_flags(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: List[str] = []
    site = _site(tmp_path)
    reply_spec = REPLY.get("design_spec", REPLY)
    (site / "content" / "content.json").write_text(json.dumps(scaffold(reply_spec)))
    _patch_run(monkeypatch, site, calls)
    blob = {**copy.deepcopy(RAW), "jobId": str(uuid.uuid4()), "organizationId": str(uuid.uuid4())}
    assert run_module.main(["--job-dir", str(tmp_path / "job"), "--content-provider", "mock"], json.dumps(blob)) == 0
    result = json.loads((tmp_path / "job" / "result.json").read_text())
    assert result["content_model"] == "mock:scripted" and content_node.FLAG_SAMPLE in [f["code"] for f in result["flags"]]
    assert len(calls) == 1


def test_the_cli_reruns_the_agent_on_a_built_job(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    site = _site(tmp_path)
    calls: List[str] = []
    (tmp_path / "state.json").write_text(_state(site).model_dump_json())
    monkeypatch.setattr(content_cli, "run_content", partial(content_node.run_content, rebuild=_rebuilds(calls)))
    assert content_cli.main(["--job-dir", str(tmp_path), "--provider", "mock"]) == 0
    state = PipelineState.model_validate_json((tmp_path / "state.json").read_text())
    assert state.content_output is not None and state.content_output.remaining == []
    assert json.loads((tmp_path / "result.json").read_text())["status"] == "succeeded"
    assert content_cli.main(["--job-dir", str(tmp_path / "missing")]) == 2


def test_facts_missing_from_the_intake_are_samples_whatever_the_model_says() -> None:
    intake = json.dumps({"answers": {"organizationDescription": "Since 1982 we have served 1,200 families.", "brandColors": "#2E7D32"}})
    stat = Block("stats-1", "stats-bold", "/", "stats.stat_1", "stat", None, ())
    assert unsupported_facts(stat, {"value": "1200", "label": "families served"}, intake) == []
    assert unsupported_facts(stat, {"value": "35+", "label": "partners"}, intake) == ["35"]
    hours = Block("contact-1", "contact-block", "/contact", "contact.hours", "label", 40, ())
    assert unsupported_facts(hours, "Monday - Friday, 9am - 5pm", intake) == ["9", "5"]
    email = Block("contact-1", "contact-block", "/contact", "contact.email", "label", 40, ())
    assert unsupported_facts(email, "info@pvfb.example.org", intake) == ["info@pvfb.example.org"]
    team = Block("team-1", "team-bold", "/team", "team.members", "items", 60, ())
    assert unsupported_facts(team, [{"title": "Jane Doe", "body": "Executive Director"}], intake) == ["Jane Doe"]
    story = Block("story-1", "story-bold", "/about", "story.body", "body", 400, ())
    assert unsupported_facts(story, "Since 1982 we have fed our neighbors.", intake) == []
    assert unsupported_facts(story, "Learn more on our about page.", intake) == []


async def test_a_model_that_hides_made_up_facts_is_still_flagged() -> None:
    filled = await run_content_agent(MockContentModel(), spec=SPEC, content=scaffold(SPEC), intake=INTAKE, job_id="j")
    content = copy.deepcopy(filled.content)
    content["sections"]["stats-1"]["stats.stat_2"] = {"value": "00", "label": "[PLACEHOLDER] stats.stat_2"}
    model = ScriptedModel(
        [
            call("write_blocks", {"section_id": "stats-1", "blocks": [{"block_id": "stats.stat_2", "value": {"value": "1,200", "label": "families served monthly"}, "invented": False}]}, "a"),
            call("finish", {"summary": "done"}, "b"),
        ]
    )
    result = await run_content_agent(model, spec=SPEC, content=content, intake=INTAKE, job_id="j")
    assert result.invented == ["stats-1/stats.stat_2"]
