"""The account's model list: ``GET https://api.openai.com/v1/models`` (PRD-268 section 6.5).

The plan route answers ``{"models": [...]}``, not OpenAI's usual ``{"data": [...]}``. The live
Phase 0 probe (2026-11-30) listed twelve models with ``visibility`` ``list`` or ``hide``; each
has, among others, ``slug`` (what a request sends), ``display_name``, ``visibility``,
``supported_reasoning_levels``, ``context_window`` and ``supports_parallel_tool_calls``.
Only ``list`` models are offered, in the server's order.

The probe recorded the *keys*, not the shape of ``supported_reasoning_levels``; this parser
reads a list of level names or a list of objects with an ``effort`` name, and drops anything
else, so a shape it does not know costs the level list and never the model.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

__all__ = [
    "MODELS_URL",
    "ChatGPTModel",
    "ModelListShapeError",
    "model_to_json",
    "models_from_json",
    "parse_models",
]

MODELS_URL: Final = "https://api.openai.com/v1/models"
#: The only visibility offered; the probe also saw ``hide``.
LISTED: Final = "list"
#: A model id longer than this is dropped as unusable.
MAX_SLUG_CHARS: Final = 200
MAX_DISPLAY_CHARS: Final = 80
MAX_LEVELS: Final = 16


class ModelListShapeError(ValueError):
    """The answer is not a usable model list; ``failure`` is the catalog's failure class."""

    def __init__(self, failure: str) -> None:
        super().__init__(failure)
        self.failure = failure


@dataclass(frozen=True, slots=True)
class ChatGPTModel:
    """One listed model of the account. ``context_window`` is ``0`` when the list omits it."""

    slug: str
    display_name: str
    reasoning_levels: tuple[str, ...] = ()
    context_window: int = 0
    parallel_tool_calls: bool | None = None

    @property
    def label(self) -> str:
        """The name a person sees: ``display_name``, else the slug."""
        return self.display_name or self.slug


def _usable(text: object, limit: int) -> str:
    if not isinstance(text, str):
        return ""
    cleaned = " ".join(text.split())
    return cleaned if cleaned.isprintable() and len(cleaned) <= limit else ""


def _levels(raw: object) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    found: list[str] = []
    for item in raw[:MAX_LEVELS]:
        name = item.get("effort") if isinstance(item, Mapping) else item
        text = _usable(name, 24)
        if text and text not in found:
            found.append(text)
    return tuple(found)


def parse_models(payload: object) -> tuple[ChatGPTModel, ...]:
    """The ``visibility == "list"`` models of a ``/v1/models`` answer, in server order.

    :raises ModelListShapeError: ``no_list`` when there is no ``models`` array, ``no_models``
        when it holds no listed model.
    """
    items = payload.get("models") if isinstance(payload, Mapping) else None
    if not isinstance(items, list):
        raise ModelListShapeError("no_list")
    found: dict[str, ChatGPTModel] = {}
    for item in items:
        if not isinstance(item, Mapping) or item.get("visibility") != LISTED:
            continue
        slug = _usable(item.get("slug"), MAX_SLUG_CHARS)
        if not slug or " " in slug or slug.startswith("-") or slug in found:
            continue
        window = item.get("context_window")
        parallel = item.get("supports_parallel_tool_calls")
        found[slug] = ChatGPTModel(
            slug=slug,
            display_name=_usable(item.get("display_name"), MAX_DISPLAY_CHARS),
            reasoning_levels=_levels(item.get("supported_reasoning_levels")),
            context_window=window
            if isinstance(window, int) and not isinstance(window, bool) and window > 0
            else 0,
            parallel_tool_calls=parallel if isinstance(parallel, bool) else None,
        )
    if not found:
        raise ModelListShapeError("no_models")
    return tuple(found.values())


def model_to_json(model: ChatGPTModel) -> dict[str, object]:
    """The disk-cache form of *model* (no credential, no account identity)."""
    return {
        "slug": model.slug,
        "display_name": model.display_name,
        "reasoning_levels": list(model.reasoning_levels),
        "context_window": model.context_window,
        "parallel_tool_calls": model.parallel_tool_calls,
    }


def models_from_json(raw: object) -> tuple[ChatGPTModel, ...]:
    """Models from the disk-cache form; raises :class:`ValueError` on malformed content."""
    if not isinstance(raw, list):
        raise ValueError("malformed model details")
    models: list[ChatGPTModel] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise ValueError("malformed model detail")
        slug = _usable(item.get("slug"), MAX_SLUG_CHARS)
        window = item.get("context_window", 0)
        parallel = item.get("parallel_tool_calls")
        if not slug or not isinstance(window, int) or isinstance(window, bool):
            raise ValueError("malformed model detail")
        models.append(
            ChatGPTModel(
                slug=slug,
                display_name=_usable(item.get("display_name"), MAX_DISPLAY_CHARS),
                reasoning_levels=_levels(item.get("reasoning_levels")),
                context_window=max(window, 0),
                parallel_tool_calls=parallel if isinstance(parallel, bool) else None,
            )
        )
    return tuple(models)
