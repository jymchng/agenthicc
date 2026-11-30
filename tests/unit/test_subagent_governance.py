"""The nesting-depth wording a worker and a refused caller are given (SUBAGENT-23)."""

from __future__ import annotations

import pytest

from agenthicc.subagents.governance import depth_limit_message, nesting_notice, remaining_depth

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("depth", "max_depth", "left"),
    [(1, 1, 0), (1, 3, 2), (2, 3, 1), (3, 3, 0), (4, 3, 0)],
)
def test_remaining_depth_is_the_levels_below_the_worker_and_never_negative(
    depth: int, max_depth: int, left: int
) -> None:
    assert remaining_depth(depth, max_depth) == left


def test_the_refusal_names_the_depth_the_limit_and_that_no_levels_remain() -> None:
    message = depth_limit_message(2, 1)

    assert "current depth 2, limit 1" in message
    assert "Remaining nesting levels: 0" in message
    assert "subagents.max_depth" in message


def test_a_worker_that_can_spawn_is_told_what_its_pool_will_have() -> None:
    notice = nesting_notice(1, 3, can_spawn=True)

    assert "depth 1 of at most 3" in notice
    assert "2 nesting levels left" in notice
    assert "runs at depth 2, and its workers have 1 left" in notice


def test_a_worker_at_the_cap_is_told_it_cannot_spawn() -> None:
    notice = nesting_notice(2, 2, can_spawn=False)

    assert "0 nesting levels left" in notice
    assert "cannot start subagents" in notice


def test_a_worker_whose_tool_is_withheld_is_not_promised_it() -> None:
    notice = nesting_notice(1, 4, can_spawn=False)

    assert "3 nesting levels left" in notice
    assert "not available to you in this role or mode" in notice
    assert "a pool you start" not in notice
