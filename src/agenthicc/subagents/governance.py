"""Depth, fan-out, and ancestry policy for nested subagent pools."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agenthicc.config import SubagentSettings
from agenthicc.subagents.types import SubagentTypeRegistry

if TYPE_CHECKING:
    from agenthicc.plugins.registry import ToolRegistry


@dataclass(frozen=True)
class ResolvedDepthTier:
    """The most restrictive configured profile for one type at one depth."""

    allowed_tools: frozenset[str] | None = None
    allowed_models: frozenset[str] | None = None


def resolve_depth_tier(
    settings: SubagentSettings,
    depth: int,
    agent_type: str,
) -> ResolvedDepthTier:
    """Resolve the nearest configured type profile, inheriting missing fields."""
    allowed_tools: frozenset[str] | None = None
    allowed_models: frozenset[str] | None = None
    for configured_depth in sorted(key for key in settings.depth_tiers if key <= depth):
        tier = settings.depth_tiers[configured_depth].get(agent_type)
        if tier is None:
            continue
        if tier.allowed_tools is not None:
            allowed_tools = frozenset(tier.allowed_tools)
        if tier.allowed_models is not None:
            allowed_models = frozenset(tier.allowed_models)
    return ResolvedDepthTier(allowed_tools, allowed_models)


def remaining_depth(depth: int, max_depth: int) -> int:
    """Nesting levels a worker at *depth* has left under *max_depth*, never negative."""
    return max(0, max_depth - depth)


def depth_limit_message(depth: int, max_depth: int) -> str:
    """The refusal for a pool deeper than *max_depth*, naming the levels left (none)."""
    return (
        f"Subagent depth limit exceeded: current depth {depth}, limit {max_depth}. "
        "Remaining nesting levels: 0. "
        "Increase subagents.max_depth to allow nested pools."
    )


def nesting_notice(depth: int, max_depth: int, *, can_spawn: bool) -> str:
    """The system-prompt section telling a worker how much nesting it has left.

    *can_spawn* is whether the worker was actually given ``spawn_subagents``, so
    the text states what it has, not what the configuration might allow.
    """
    left = remaining_depth(depth, max_depth)
    head = (
        f"\n\n## NESTING DEPTH\nYou are a subagent at depth {depth} of at most {max_depth}. "
        f"You have {left} nesting level{'' if left == 1 else 's'} left"
    )
    if can_spawn:
        return (
            f"{head}. spawn_subagents is available to you: a pool you start runs at depth "
            f"{depth + 1}, and its workers have {max(0, left - 1)} left. A worker with 0 left "
            "cannot start subagents, so give such work a self-contained task."
        )
    if left == 0:
        return (
            f"{head}: you cannot start subagents and spawn_subagents is not available to "
            "you. Do the work with your own tools."
        )
    return (
        f"{head}, but spawn_subagents is not available to you in this role or mode. "
        "Do the work with your own tools."
    )


def expand_tool_allowlist(
    declared: frozenset[str] | None, registry: ToolRegistry | None
) -> frozenset[str] | None:
    """Expand group patterns against the current tool registry."""
    if declared is None or registry is None:
        return declared
    return frozenset(
        name
        for pattern in declared
        for name in (registry.glob_expand(pattern) if pattern.endswith(".*") else (pattern,))
    )


def validate_depth_tiers(
    settings: SubagentSettings,
    registry: SubagentTypeRegistry,
    allowed_models: frozenset[str] | None,
    tool_registry: ToolRegistry | None = None,
) -> None:
    """Reject depth profiles that widen a type or its inherited model ceiling."""
    configured_types = {type_name for tiers in settings.depth_tiers.values() for type_name in tiers}
    for type_name in sorted(configured_types):
        spec = registry.get(type_name)
        if spec is None:
            raise ValueError(f"subagents.depth_tiers references unknown type {type_name!r}")
        type_models: set[str] | None
        if spec.model and spec.model.casefold() != "inherit":
            type_models = {spec.model}
        elif allowed_models is not None:
            type_models = set(allowed_models)
        else:
            type_models = None
        declared_tools = expand_tool_allowlist(spec.allowed_tools, tool_registry)
        prior_tools = set(declared_tools) if declared_tools is not None else None
        prior_models = type_models
        for depth in sorted(settings.depth_tiers):
            tier = settings.depth_tiers[depth].get(type_name)
            if tier is None:
                continue
            if tier.allowed_tools is not None:
                requested_tools = set(tier.allowed_tools)
                if prior_tools is not None and not requested_tools <= prior_tools:
                    extra = ", ".join(sorted(requested_tools - prior_tools))
                    raise ValueError(
                        f"subagents.depth_tiers.{depth}.{type_name}.allowed_tools grants "
                        f"tools outside the type or inherited profile: {extra}"
                    )
                prior_tools = requested_tools
            if tier.allowed_models is not None:
                requested_models = set(tier.allowed_models)
                if prior_models is None:
                    raise ValueError(
                        f"subagents.depth_tiers.{depth}.{type_name}.allowed_models cannot be "
                        "validated because the type has no declared model ceiling; configure "
                        "subagents.allowed_models or a fixed type model"
                    )
                if not requested_models <= prior_models:
                    extra_models = ", ".join(sorted(requested_models - prior_models))
                    raise ValueError(
                        f"subagents.depth_tiers.{depth}.{type_name}.allowed_models grants "
                        f"models outside the type or inherited profile: {extra_models}"
                    )
                prior_models = requested_models
