"""Tests for api.services.llm: strict-schema conversion, JSON extraction, and the LLM_MOCK path."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
from pydantic import BaseModel

from api.core.config import settings
from api.schemas.catalysts import CandidatesDraft, PredictionsDraft
from api.schemas.research import ResearchDraft
from api.services import llm
from api.services.llm import LLMError, extract_json, strict_schema

STRIPPED = {"default", "title", "minimum", "maximum", "minLength", "maxLength", "pattern", "format", "examples"}
DRAFTS = [PredictionsDraft, CandidatesDraft, ResearchDraft]


# --------------------------------------------------------------------------- helpers


def object_nodes(schema: dict[str, Any]):
    """Yield every schema node that describes an object (root, nested, $defs)."""

    def walk(node: Any):
        if isinstance(node, list):
            for n in node:
                yield from walk(n)
            return
        if not isinstance(node, dict):
            return
        if "properties" in node or node.get("type") == "object":
            yield node
        for key, value in node.items():
            if key == "properties":
                for prop_schema in value.values():  # property names are not schema keywords
                    yield from walk(prop_schema)
            elif key == "$defs":
                for def_schema in value.values():
                    yield from walk(def_schema)
            else:
                yield from walk(value)

    yield from walk(schema)


def schema_keys(schema: dict[str, Any]):
    """Yield every keyword used anywhere in the schema (skipping property and $defs names)."""

    def walk(node: Any):
        if isinstance(node, list):
            for n in node:
                yield from walk(n)
            return
        if not isinstance(node, dict):
            return
        for key, value in node.items():
            if key in ("properties", "$defs"):
                for sub in value.values():
                    yield from walk(sub)
                continue
            yield key
            yield from walk(value)

    yield from walk(schema)


def find_property(schema: dict[str, Any], def_name: str | None, prop: str) -> dict[str, Any]:
    node = schema if def_name is None else schema["$defs"][def_name]
    return node["properties"][prop]


# --------------------------------------------------------------------------- strict_schema


@pytest.mark.parametrize("model_cls", DRAFTS, ids=[m.__name__ for m in DRAFTS])
def test_strict_schema_every_object_is_closed_and_fully_required(model_cls: type[BaseModel]):
    schema = strict_schema(model_cls)
    nodes = list(object_nodes(schema))
    assert nodes, "expected at least the root object"
    for node in nodes:
        assert node.get("type") == "object"
        assert node.get("additionalProperties") is False, node
        props = node.get("properties", {})
        assert set(node.get("required", [])) == set(props.keys()), node
        assert len(node["required"]) == len(props)


@pytest.mark.parametrize("model_cls", DRAFTS, ids=[m.__name__ for m in DRAFTS])
def test_strict_schema_covers_nested_defs(model_cls: type[BaseModel]):
    schema = strict_schema(model_cls)
    assert "$defs" in schema and schema["$defs"], "drafts nest sub-models, so $defs must be present"
    for name, definition in schema["$defs"].items():
        assert definition.get("additionalProperties") is False, name
        assert set(definition["required"]) == set(definition["properties"]), name


@pytest.mark.parametrize("model_cls", DRAFTS, ids=[m.__name__ for m in DRAFTS])
def test_strict_schema_strips_unsupported_keywords(model_cls: type[BaseModel]):
    schema = strict_schema(model_cls)
    used = set(schema_keys(schema))
    assert not (used & STRIPPED), used & STRIPPED
    # the raw pydantic schema does carry titles, so the stripping is doing real work
    raw = model_cls.model_json_schema()
    assert "title" in set(schema_keys(raw))


def test_strict_schema_keeps_property_named_title():
    # PredictionDraft has a field literally called "title"; it must survive as a property
    schema = strict_schema(PredictionsDraft)
    pred = schema["$defs"]["PredictionDraft"]
    assert "title" in pred["properties"]
    assert pred["properties"]["title"] == {"type": "string"}
    assert "title" in pred["required"]


@pytest.mark.parametrize(
    "model_cls, def_name, prop, values",
    [
        (PredictionsDraft, "Resolution", "type", ["scheduled_event", "official_announcement", "data_print", "filing", "price_or_index_level", "other"]),
        (CandidatesDraft, "CandidateDraft", "direction", ["benefits", "harmed"]),
        (CandidatesDraft, "CandidateDraft", "exposure_type", ["pure_play", "major_segment", "diversified"]),
        (CandidatesDraft, "CandidateDraft", "time_to_impact", ["<1q", "1-2q", "2-4q", ">1y"]),
        (CandidatesDraft, "CandidateDraft", "linkage", ["direct", "indirect"]),
        (ResearchDraft, "CatalystLink", "materiality", ["low", "medium", "high"]),
        (ResearchDraft, "Step", "status", ["done", "pending", "unknown"]),
        (ResearchDraft, "PricedIn", "verdict", ["low", "partial", "high"]),
        (ResearchDraft, "Risk", "severity", ["low", "medium", "high"]),
    ],
)
def test_strict_schema_keeps_literal_enums(model_cls, def_name, prop, values):
    node = find_property(strict_schema(model_cls), def_name, prop)
    assert node.get("enum") == values
    assert node.get("type") == "string"


def test_strict_schema_keeps_structure_and_refs():
    schema = strict_schema(PredictionsDraft)
    assert list(schema["properties"]) == ["predictions", "focus_note"]
    assert schema["properties"]["predictions"] == {"type": "array", "items": {"$ref": "#/$defs/PredictionDraft"}}
    pred = schema["$defs"]["PredictionDraft"]
    assert pred["properties"]["probability"] == {"$ref": "#/$defs/ProbabilityDraft"}
    assert pred["properties"]["already_in_headlines"] == {"type": "boolean"}
    assert pred["properties"]["search_terms"] == {"type": "array", "items": {"type": "string"}}
    assert schema["$defs"]["Adjustment"]["properties"]["points"] == {"type": "integer"}


def test_strict_schema_does_not_mutate_pydantic_schema_cache():
    before = json.dumps(PredictionsDraft.model_json_schema(), sort_keys=True)
    strict_schema(PredictionsDraft)
    after = json.dumps(PredictionsDraft.model_json_schema(), sort_keys=True)
    assert before == after
    assert "title" in PredictionsDraft.model_json_schema()


def test_strict_schema_strips_field_constraints_from_a_constrained_model():
    from pydantic import Field

    class Constrained(BaseModel):
        pct: int = Field(default=50, ge=1, le=99, title="Pct", description="a percentage", examples=[10])
        code: str = Field(min_length=2, max_length=5, pattern=r"^[A-Z]+$")
        when: str = Field(json_schema_extra={"format": "date"})

    schema = strict_schema(Constrained)
    used = set(schema_keys(schema))
    assert not (used & STRIPPED), used & STRIPPED
    assert schema["required"] == ["pct", "code", "when"]  # defaults are made required too
    assert schema["properties"]["pct"] == {"type": "integer", "description": "a percentage"}


# --------------------------------------------------------------------------- extract_json


def test_extract_json_plain():
    assert extract_json('{"a": 1, "b": [1, 2]}') == {"a": 1, "b": [1, 2]}
    assert extract_json('  \n {"a": 1} \n ') == {"a": 1}


@pytest.mark.parametrize(
    "text",
    [
        '```json\n{"a": 1, "b": "x"}\n```',
        '```\n{"a": 1, "b": "x"}\n```',
        'Here is the JSON you asked for:\n```json\n{"a": 1, "b": "x"}\n```\nLet me know if you need changes.',
    ],
)
def test_extract_json_strips_code_fences(text: str):
    assert extract_json(text) == {"a": 1, "b": "x"}


@pytest.mark.parametrize(
    "text, expected",
    [
        ('{"a": 1, "b": [1, 2,],}', {"a": 1, "b": [1, 2]}),
        ('{"a": {"c": 2, }, }', {"a": {"c": 2}}),
        ('```json\n{"a": 1,\n}\n```', {"a": 1}),
    ],
)
def test_extract_json_tolerates_trailing_commas(text: str, expected):
    assert extract_json(text) == expected


def test_extract_json_finds_object_inside_prose():
    text = 'Sure. The result is {"a": 1, "nested": {"b": [true, null]}} and that is all.'
    assert extract_json(text) == {"a": 1, "nested": {"b": [True, None]}}


def test_extract_json_prefers_whole_text_when_valid():
    # a valid top-level array must not be replaced by an inner object
    assert extract_json('[{"a": 1}, {"a": 2}]') == [{"a": 1}, {"a": 2}]


@pytest.mark.parametrize("text", ["", "no json here", "{not json", "```json\n{oops}\n```", "{'single': 'quotes'}"])
def test_extract_json_raises_llm_error(text: str):
    with pytest.raises(LLMError, match="not valid JSON"):
        extract_json(text)


# --------------------------------------------------------------------------- chat_json in mock mode


@pytest.fixture
def mock_llm(monkeypatch: pytest.MonkeyPatch):
    """Force LLM_MOCK without touching the process environment (settings is a frozen dataclass)."""
    monkeypatch.setattr(llm, "settings", replace(settings, llm_mock=True, openai_api_key=""))
    monkeypatch.setattr(llm, "_active_model", None)


@pytest.mark.asyncio
async def test_chat_json_mock_returns_validated_predictions(mock_llm, monkeypatch: pytest.MonkeyPatch):
    # a network call would be a bug: make it loud
    async def boom(*args, **kwargs):
        raise AssertionError("chat_json must not call the API in mock mode")

    monkeypatch.setattr(llm, "_complete", boom)

    user = "context:\n[H1] a\n[H2] b\n[H3] c\n[H4] d\n[H5] e\n[H6] f"
    draft = await llm.chat_json("system prompt", user, PredictionsDraft, "predictions")

    assert isinstance(draft, PredictionsDraft)
    assert len(draft.predictions) == 4
    assert draft.focus_note == ""
    first = draft.predictions[0]
    assert first.resolution.type == "scheduled_event"
    assert first.probability.base_rate_pct + sum(a.points for a in first.probability.adjustments) == first.probability.estimate_pct
    # headline ids are lifted from the user prompt in order
    assert first.evidence.supporting[0].headline_ids == ["H1"]
    assert first.evidence.supporting[1].headline_ids == ["H2"]
    assert first.evidence.contrary[0].headline_ids == ["H3"]
    assert draft.predictions[1].evidence.supporting[0].headline_ids == ["H4"]
    # every prediction is a fully typed model, not a dict
    assert all(p.signals.confirmation and p.signals.invalidation for p in draft.predictions)


@pytest.mark.asyncio
async def test_chat_json_mock_falls_back_to_default_ids_without_prompt_ids(mock_llm):
    draft = await llm.chat_json("s", "no ids in here", PredictionsDraft, "predictions")
    assert draft.predictions[0].evidence.supporting[0].headline_ids == ["H1"]


@pytest.mark.asyncio
async def test_chat_json_mock_candidates_and_research(mock_llm):
    candidates = await llm.chat_json("s", "Event: interceptor award", CandidatesDraft, "candidates")
    assert isinstance(candidates, CandidatesDraft)
    assert {c.ticker for c in candidates.candidates} >= {"LMT", "RTX", "SPY"}
    research = await llm.chat_json("s", "[E1] a\n[E2] b", ResearchDraft, "research")
    assert isinstance(research, ResearchDraft)
    assert research.priced_in.verdict == "partial"
    assert research.what_must_happen[0].evidence_ids == ["E1"]


@pytest.mark.asyncio
async def test_chat_json_mock_unknown_fixture_name_raises(mock_llm):
    with pytest.raises(KeyError):
        await llm.chat_json("s", "u", PredictionsDraft, "no-such-fixture")


def test_active_model_reports_mock(mock_llm):
    assert llm.active_model() == "mock"


def test_active_model_reports_configured_model_when_not_mock(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(llm, "settings", replace(settings, llm_mock=False, model="gpt-5-test"))
    monkeypatch.setattr(llm, "_active_model", None)
    assert llm.active_model() == "gpt-5-test"
    monkeypatch.setattr(llm, "_active_model", "gpt-4o")
    assert llm.active_model() == "gpt-4o"

