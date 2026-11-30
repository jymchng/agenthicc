"""PRD-268 section 6.5: the ``{"models": [...]}`` list of ``GET /v1/models``, from the probe's keys."""

from __future__ import annotations

import pytest

from agenthicc.providers.chatgpt.models import (
    ChatGPTModel,
    ModelListShapeError,
    model_to_json,
    models_from_json,
    parse_models,
)
from tests.chatgpt_fake_server import default_models_body

pytestmark = pytest.mark.unit


def test_prd268_only_listed_models_are_kept_in_the_servers_order() -> None:
    models = parse_models(default_models_body())
    assert [model.slug for model in models] == ["gpt-6.1-sol", "gpt-6.1-luna"]
    sol = models[0]
    assert sol.display_name == "GPT-6.1 Sol" and sol.label == "GPT-6.1 Sol"
    assert sol.reasoning_levels == ("low", "medium", "high", "xhigh", "max")
    assert sol.context_window == 272000 and sol.parallel_tool_calls is True
    assert models[1].parallel_tool_calls is False


def test_prd268_the_list_is_a_models_array_not_openai_data() -> None:
    with pytest.raises(ModelListShapeError) as raised:
        parse_models({"data": [{"id": "gpt-4o"}]})
    assert raised.value.failure == "no_list"
    with pytest.raises(ModelListShapeError) as empty:
        parse_models({"models": [{"slug": "x", "visibility": "hide"}]})
    assert empty.value.failure == "no_models"


def test_prd268_an_unknown_levels_shape_costs_the_levels_and_never_the_model() -> None:
    body = {
        "models": [
            {"slug": "a", "visibility": "list", "supported_reasoning_levels": "high"},
            {
                "slug": "b",
                "visibility": "list",
                "supported_reasoning_levels": ["low", {"effort": "high"}, 5],
            },
            {"slug": "c", "visibility": "list"},
            {"slug": "a", "visibility": "list"},  # a duplicate slug is dropped
            {"slug": "has space", "visibility": "list"},
            {"visibility": "list"},
            "not a mapping",
        ]
    }
    models = parse_models(body)
    assert [(m.slug, m.reasoning_levels) for m in models] == [
        ("a", ()),
        ("b", ("low", "high")),
        ("c", ()),
    ]
    assert models[2].display_name == "" and models[2].label == "c"


def test_prd268_the_disk_form_round_trips_and_rejects_garbage() -> None:
    models = parse_models(default_models_body())
    assert models_from_json([model_to_json(model) for model in models]) == models
    for bad in ("x", [1], [{"slug": ""}], [{"slug": "a", "context_window": "big"}]):
        with pytest.raises(ValueError):
            models_from_json(bad)
    assert models_from_json([{"slug": "a"}]) == (ChatGPTModel("a", ""),)
