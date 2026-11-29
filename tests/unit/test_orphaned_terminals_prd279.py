"""What a resumed session is told about a terminal an earlier process left behind (PRD-279, G4).

Real subprocesses, a real terminal registry and a real journal. A restart is a
new ``TerminalManager`` reading a registry whose record is still active.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import cast

import pytest

from agenthicc.background.terminals import (
    TerminalManager,
    TerminalRecord,
    TerminalState,
    TerminalStore,
    orphan_liveness,
)
from agenthicc.runners.process_lease import process_identity
from agenthicc.runners.session_conversation import SessionConversation
from agenthicc.subagents.communication import PoolContinuationRegistry
from agenthicc.subagents.delivery import JournalNoticeSource, PendingNotice, deliver_notices
from agenthicc.tools.exec import StopTerminalTool

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(os.name == "nt", reason="the fixture starts a POSIX process group"),
]

SESSION = "prd-279-orphans"
SLEEPER = "import sys, time; print('building', flush=True); time.sleep(120)"


@pytest.fixture
async def sleeper() -> AsyncIterator[asyncio.subprocess.Process]:
    """A long-running process in its own group, as a background terminal starts one."""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        SLEEPER,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    yield process
    if process.returncode is None:
        process.kill()
    await process.wait()


def _left_running(
    tmp_path: Path, *, pid: int | None, token: str, terminal_id: str = "term-left"
) -> None:
    """Write the record a process that died mid-command leaves in the registry."""
    TerminalStore(tmp_path / "registry").upsert(
        TerminalRecord(
            terminal_id=terminal_id,
            session_id=SESSION,
            project_root=str(tmp_path),
            cwd=str(tmp_path),
            kind="exec",
            command="make build",
            label="the build",
            state=TerminalState.RUNNING,
            created_at=time.time() - 90,
            started_at=time.time() - 90,
            pid=pid,
            pgid=pid,
            stdout="compiling module 7 of 9\n",
            process_start_token=token,
        )
    )


def _restarted(tmp_path: Path) -> TerminalManager:
    return TerminalManager(
        session_id=SESSION, cwd=tmp_path, store_root=tmp_path / "registry", cancel_grace_s=2.0
    )


def _conversation(tmp_path: Path) -> SessionConversation:
    return SessionConversation.open(
        SESSION, max_tokens=20_000, journal_path=tmp_path / "journal.jsonl"
    )


def _claim(
    conversation: SessionConversation, manager: TerminalManager
) -> tuple[PendingNotice, ...]:
    return JournalNoticeSource(
        conversation.journal, PoolContinuationRegistry(), terminals=manager
    ).claim()


def _token(pid: int) -> str:
    identity = process_identity(pid)
    assert identity is not None, "this platform exposes no process start identity"
    return identity[1]


async def test_a_live_orphan_is_announced_once_with_its_pid_and_can_be_stopped(
    tmp_path: Path, sleeper: asyncio.subprocess.Process
) -> None:
    _left_running(tmp_path, pid=sleeper.pid, token=_token(sleeper.pid))
    manager, conversation = _restarted(tmp_path), _conversation(tmp_path)
    try:
        record = manager.get("term-left")
        assert record is not None and record.state is TerminalState.ORPHANED
        assert orphan_liveness(record) == "alive"

        (notice,) = _claim(conversation, manager)
        assert notice.message_id == "terminal:term-left:orphaned"
        assert notice.state == "orphaned"
        assert "was orphaned: the session restarted before it finished" in notice.text
        assert f"still running as pid {sleeper.pid}" in notice.text
        assert f"It was started in {tmp_path} as: make build" in notice.text
        assert "will not reattach" in notice.text
        assert 'stop_terminal(terminal_id="term-left")' in notice.text
        assert "or leave it running" in notice.text
        assert "compiling module 7 of 9" in notice.text

        deliver_notices((notice,), cast("object", conversation.memory), None)  # type: ignore[arg-type]
        assert _claim(conversation, manager) == ()
        # Being told changes nothing: the process runs until the agent decides.
        assert sleeper.returncode is None and orphan_liveness(record) == "alive"

        result = await StopTerminalTool().execute(
            {"terminal_id": "term-left"}, {"terminal_manager": manager}
        )

        assert result["orphan"] == "stopped" and result["stop_requested"] is True
        assert result["state"] == "stopped"
        assert result["message"] == f"The orphaned process (pid {sleeper.pid}) was stopped."
        assert await asyncio.wait_for(sleeper.wait(), timeout=5) != 0
        assert record.state is TerminalState.STOPPED
        assert record.cleanup_result == "orphan_stopped"
        stored = TerminalStore(tmp_path / "registry").get("term-left")
        assert stored is not None and stored.state is TerminalState.STOPPED
        # The stop is the agent's own act, so it is not announced back to it.
        assert _claim(conversation, manager) == ()
    finally:
        conversation.close()
        await manager.close()


async def test_an_orphan_whose_process_is_gone_is_announced_with_its_last_output(
    tmp_path: Path, sleeper: asyncio.subprocess.Process
) -> None:
    pid, token = sleeper.pid, _token(sleeper.pid)
    sleeper.kill()
    await sleeper.wait()
    _left_running(tmp_path, pid=pid, token=token)
    manager, conversation = _restarted(tmp_path), _conversation(tmp_path)
    try:
        record = manager.get("term-left")
        assert record is not None and orphan_liveness(record) == "gone"

        (notice,) = _claim(conversation, manager)
        assert "Its process is no longer running." in notice.text
        assert "The output below is the last recorded before the restart." in notice.text
        assert "compiling module 7 of 9" in notice.text
        assert "stop_terminal" not in notice.text

        result = await StopTerminalTool().execute(
            {"terminal_id": "term-left"}, {"terminal_manager": manager}
        )
        assert result["orphan"] == "gone" and result["stop_requested"] is False
        assert record.state is TerminalState.ORPHANED
    finally:
        conversation.close()
        await manager.close()


async def test_a_pid_without_a_recorded_identity_is_never_signalled(
    tmp_path: Path, sleeper: asyncio.subprocess.Process
) -> None:
    # A record written before start identities were stored has none.
    _left_running(tmp_path, pid=sleeper.pid, token="")
    manager, conversation = _restarted(tmp_path), _conversation(tmp_path)
    try:
        record = manager.get("term-left")
        assert record is not None and orphan_liveness(record) == "unverified"

        (notice,) = _claim(conversation, manager)
        assert f"A process has its pid {sleeper.pid}" in notice.text
        assert "stop_terminal will not signal it" in notice.text

        result = await StopTerminalTool().execute(
            {"terminal_id": "term-left", "force": True}, {"terminal_manager": manager}
        )
        assert result["orphan"] == "unverified" and result["stop_requested"] is False
        assert "nothing was signalled" in str(result["message"])
        await asyncio.sleep(0.2)
        assert sleeper.returncode is None
        assert record.state is TerminalState.ORPHANED
    finally:
        conversation.close()
        await manager.close()


async def test_a_reused_pid_is_not_the_orphan(
    tmp_path: Path, sleeper: asyncio.subprocess.Process
) -> None:
    # The recorded process is gone and another one now has its pid.
    _left_running(tmp_path, pid=sleeper.pid, token="another-boot:1")
    manager = _restarted(tmp_path)
    try:
        record = manager.get("term-left")
        assert record is not None and orphan_liveness(record) == "gone"

        assert await manager.stop_orphan("term-left", force=True) == "gone"
        await asyncio.sleep(0.2)
        assert sleeper.returncode is None
    finally:
        await manager.close()


async def test_only_an_orphan_of_this_session_is_stopped_this_way(
    tmp_path: Path, sleeper: asyncio.subprocess.Process
) -> None:
    _left_running(tmp_path, pid=sleeper.pid, token=_token(sleeper.pid))
    other = TerminalManager(
        session_id="another-session", cwd=tmp_path, store_root=tmp_path / "registry"
    )
    try:
        assert await other.stop_orphan("term-left", force=True) == "not_orphaned"
        assert await other.stop_orphan("term-unknown") == "not_orphaned"
        await asyncio.sleep(0.2)
        assert sleeper.returncode is None
    finally:
        await other.close()


async def test_a_terminal_records_the_identity_of_the_process_it_starts(tmp_path: Path) -> None:
    manager = _restarted(tmp_path)
    try:
        started = await manager.start(argv=[sys.executable, "-c", SLEEPER], label="sleeper")
        assert started["ok"] is True, started
        record = manager.get(str(started["terminal_id"]))
        assert record is not None and record.pid is not None
        assert record.process_start_token == _token(record.pid)
        stored = TerminalStore(tmp_path / "registry").get(record.terminal_id)
        assert stored is not None and stored.process_start_token == record.process_start_token
        # A live terminal is stopped through its owner, not as an orphan.
        assert await manager.stop_orphan(record.terminal_id) == "not_orphaned"
        result = await StopTerminalTool().execute(
            {"terminal_id": record.terminal_id}, {"terminal_manager": manager}
        )
        assert result["stop_requested"] is True and "orphan" not in result
    finally:
        await manager.close()


async def test_an_orphan_nobody_was_told_about_survives_a_second_restart(
    tmp_path: Path, sleeper: asyncio.subprocess.Process
) -> None:
    _left_running(tmp_path, pid=sleeper.pid, token=_token(sleeper.pid))
    first = _restarted(tmp_path)  # marks it orphaned; no turn runs before this process ends
    orphaned = first.get("term-left")
    assert orphaned is not None and orphaned.finished_at is not None
    await first.close()
    assert sleeper.returncode is None, "closing a manager never stops an orphan"

    second, conversation = _restarted(tmp_path), _conversation(tmp_path)
    try:
        assert orphaned.finished_at < second.started_at
        (notice,) = _claim(conversation, second)
        assert notice.message_id == "terminal:term-left:orphaned"
        assert f"still running as pid {sleeper.pid}" in notice.text
        deliver_notices((notice,), cast("object", conversation.memory), None)  # type: ignore[arg-type]
    finally:
        await second.close()

    # Once the journal holds the notice, a later restart does not repeat it.
    third = _restarted(tmp_path)
    try:
        assert [record.terminal_id for record in third.unannounced_finished()] == ["term-left"]
        assert _claim(conversation, third) == ()
        assert third.unannounced_finished() == []
    finally:
        conversation.close()
        await third.close()


async def test_a_process_that_does_not_lead_its_group_is_signalled_alone(
    tmp_path: Path, sleeper: asyncio.subprocess.Process
) -> None:
    bystander = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        SLEEPER,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    _left_running(tmp_path, pid=sleeper.pid, token=_token(sleeper.pid))
    manager = _restarted(tmp_path)
    try:
        record = manager.get("term-left")
        assert record is not None
        # Only the pid's identity was verified. A recorded group that the pid
        # does not lead is somebody else's, here the bystander's.
        record.pgid = bystander.pid

        assert await manager.stop_orphan("term-left") == "stopped"

        assert await asyncio.wait_for(sleeper.wait(), timeout=5) != 0
        await asyncio.sleep(0.2)
        assert bystander.returncode is None
    finally:
        if bystander.returncode is None:
            bystander.kill()
        await bystander.wait()
        await manager.close()


async def test_an_orphan_that_survives_the_signals_is_reported_as_still_running(
    tmp_path: Path, sleeper: asyncio.subprocess.Process, monkeypatch: pytest.MonkeyPatch
) -> None:
    import agenthicc.background.terminals as terminals

    _left_running(tmp_path, pid=sleeper.pid, token=_token(sleeper.pid))
    manager = TerminalManager(
        session_id=SESSION, cwd=tmp_path, store_root=tmp_path / "registry", cancel_grace_s=0.1
    )
    signals: list[bool] = []
    monkeypatch.setattr(terminals, "_signal_orphan", lambda record, *, force: signals.append(force))
    try:
        result = await StopTerminalTool().execute(
            {"terminal_id": "term-left"}, {"terminal_manager": manager}
        )

        assert signals == [False, True], "a graceful signal, then a forced one"
        assert result["orphan"] == "still_running" and result["stop_requested"] is False
        assert "did not exit" in str(result["message"])
        record = manager.get("term-left")
        assert record is not None and record.state is TerminalState.ORPHANED
        assert record.cleanup_result == "cleanup_unproven"
        assert sleeper.returncode is None
    finally:
        await manager.close()
