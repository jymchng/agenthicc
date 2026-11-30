"""PRD-272 Part B: the shared, opt-in editable work plan for generated workflows."""

from __future__ import annotations

import json

import pytest

from agenthicc.workflows.phase_plan import (
    MAX_RECEIPTS,
    PlanError,
    UnitStatus,
    WorkPlan,
    make_work_plan_tools,
)

pytestmark = pytest.mark.unit


def _plan(*texts: str) -> WorkPlan:
    plan = WorkPlan()
    for text in texts:
        plan.append(text)
    return plan


def test_ids_are_stable_across_inserts_and_every_mutation_commits_a_receipt() -> None:
    plan = _plan("a", "b")
    receipt = plan.insert(0, "first")
    assert [u.unit_id for u in plan.units] == ["u3", "u1", "u2"]
    assert receipt.operation == "insert" and receipt.revision == 3
    assert plan.get("u1") is not None and plan.get("u1").text == "a"
    assert [r.revision for r in plan.receipts] == [1, 2, 3]


def test_postponed_units_run_after_eligible_ones_and_bring_forward_reverses_it() -> None:
    plan = _plan("a", "b", "c")
    plan.postpone("u1", "waits on b")
    next_unit = plan.next_unit()
    assert next_unit is not None and next_unit.unit_id == "u2"
    plan.bring_forward("u1", "it is urgent after all")
    first = plan.next_unit()
    assert first is not None and first.unit_id == "u1"
    assert first.status is UnitStatus.PENDING


def test_skip_never_claims_verification_and_delete_is_logical() -> None:
    plan = _plan("a", "b")
    plan.skip("u1", "not needed")
    plan.delete("u2", "duplicate")
    assert plan.get("u1").status is UnitStatus.SKIPPED  # type: ignore[union-attr]
    assert plan.get("u1").status is not UnitStatus.DONE  # type: ignore[union-attr]
    assert len(plan.units) == 2
    assert plan.live_units() == [plan.get("u1")]
    assert plan.next_unit() is None


@pytest.mark.parametrize(
    ("call", "fragment"),
    [
        (lambda p: p.append(""), "unit text"),
        (lambda p: p.append("x" * 11), "limit is 10"),
        (lambda p: p.insert(9, "x"), "outside 0.."),
        (lambda p: p.postpone("u99", "why"), "No unit"),
        (lambda p: p.skip("u1", ""), "reason"),
        (lambda p: p.skip("u1", "y" * 6), "limit is 5"),
    ],
)
def test_limits_and_bad_input_are_rejected_with_a_fix_and_change_nothing(
    call: object, fragment: str
) -> None:
    plan = WorkPlan(max_text_chars=10, max_reason_chars=5)
    plan.append("one")
    before = json.dumps(plan.to_payload(), sort_keys=True)
    with pytest.raises(PlanError) as caught:
        call(plan)  # type: ignore[operator]
    assert fragment in caught.value.error
    assert caught.value.fix
    assert json.dumps(plan.to_payload(), sort_keys=True) == before


def test_unit_limit_rejects_rather_than_truncates() -> None:
    plan = WorkPlan(max_units=2)
    plan.append("a")
    plan.append("b")
    with pytest.raises(PlanError, match="limit"):
        plan.append("c")
    assert len(plan.units) == 2


def test_terminal_units_cannot_be_edited_again() -> None:
    plan = _plan("a")
    plan.delete("u1", "gone")
    with pytest.raises(PlanError, match="deleted"):
        plan.postpone("u1", "again")


def test_receipts_are_bounded() -> None:
    plan = WorkPlan()
    for index in range(MAX_RECEIPTS + 5):
        plan.append(f"unit {index}")
    assert len(plan.receipts) == MAX_RECEIPTS
    assert plan.receipts[-1].revision == MAX_RECEIPTS + 5


def test_runner_start_and_complete_record_evidence() -> None:
    plan = _plan("a")
    plan.start("u1")
    with pytest.raises(PlanError, match="cannot start"):
        plan.start("u1")
    plan.complete("u1", "tests passed")
    assert plan.get("u1").status is UnitStatus.DONE  # type: ignore[union-attr]
    with pytest.raises(PlanError, match="not active"):
        plan.complete("u1", "again")


def test_round_trip_through_json_keeps_everything() -> None:
    plan = _plan("a", "b")
    plan.postpone("u1", "later")
    plan.start("u2")
    restored = WorkPlan.from_payload(json.loads(json.dumps(plan.to_payload())))
    assert restored.to_payload() == plan.to_payload()
    restored.append("c")
    assert restored.units[-1].unit_id == "u3"


@pytest.mark.parametrize(
    "payload",
    [
        "nope",
        {},
        {**_plan("a").to_payload(), "units": "x"},
        {**_plan("a").to_payload(), "units": [{"unit_id": "u1"}]},
        {
            **_plan("a", "b").to_payload(),
            "units": [
                {"unit_id": "u1", "text": "a", "status": "pending", "created_revision": 1},
                {"unit_id": "u1", "text": "b", "status": "pending", "created_revision": 2},
            ],
        },
        {
            **_plan("a").to_payload(),
            "units": [{"unit_id": "u1", "text": "a", "status": "bogus", "created_revision": 1}],
        },
    ],
)
def test_malformed_payload_is_refused(payload: object) -> None:
    with pytest.raises(PlanError):
        WorkPlan.from_payload(payload)


def test_render_lists_ids_and_status_for_the_dynamic_prompt() -> None:
    plan = _plan("write docs")
    plan.skip("u1", "n/a")
    text = plan.render()
    assert "u1 [skipped] write docs" in text and "revision 2" in text


async def test_tools_expose_exactly_the_queue_operations() -> None:
    plan = WorkPlan()
    tools = {getattr(t, "__name__", ""): t for t in make_work_plan_tools(plan)}
    assert set(tools) == {
        "append_unit",
        "insert_unit",
        "postpone_unit",
        "bring_forward_unit",
        "skip_unit",
        "delete_unit",
    }
    added = await tools["append_unit"]("do it")  # type: ignore[operator]
    assert added["ok"] is True and added["receipt"]["unit_id"] == "u1"
    refused = await tools["skip_unit"]("u9", "why")  # type: ignore[operator]
    assert refused["ok"] is False and "u1" in refused["fix"]
    # No tool takes a prompt, a tool name or a capability.
    for name, function in tools.items():
        parameters = set(getattr(function, "__annotations__", {})) - {"return"}
        assert parameters <= {"text", "index", "unit_id", "reason"}, name
