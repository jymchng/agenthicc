"""Permanent deletion of a saved foreground session (agents hub, History tab).

Every store is redirected into ``tmp_path``; nothing here may reach the real
``~/.agenthicc``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from agenthicc.runners.session_lease import SessionOwnerStore
from agenthicc.sessions import (
    SavedSessionBusyError,
    SavedSessionError,
)
from agenthicc.tui.runtime import session_log

pytestmark = pytest.mark.unit


@dataclass(frozen=True)
class Stores:
    """The four places a saved session lives, all under one temp tree."""

    sessions: Path
    service: Path
    project: Path

    @property
    def canonical_index(self) -> Path:
        return self.sessions / "index.json"

    @property
    def legacy_index(self) -> Path:
        return self.project / ".agenthicc" / "sessions.json"

    @property
    def legacy_logs(self) -> Path:
        return self.project / ".agenthicc" / "sessions"

    def seed(self, session_id: str) -> None:
        directory = self.sessions / session_id
        (directory / "cassette").mkdir(parents=True)
        (directory / "conversation.jsonl").write_text("{}\n", encoding="utf-8")
        (directory / "cassette" / "cassette.jsonl").write_text("{}\n", encoding="utf-8")
        (self.sessions / f"{session_id}.jsonl").write_text("{}\n", encoding="utf-8")
        self.service.mkdir(parents=True, exist_ok=True)
        (self.service / f"{session_id}.jsonl").write_text("{}\n", encoding="utf-8")
        self.legacy_logs.mkdir(parents=True, exist_ok=True)
        (self.legacy_logs / f"{session_id}.jsonl").write_text("{}\n", encoding="utf-8")
        self._add(self.canonical_index, session_id, {"cwd": str(self.project), "last_active": 1.0})
        self._add(self.legacy_index, session_id, {"cwd": str(self.project), "last_used": 1.0})

    @staticmethod
    def _add(path: Path, session_id: str, record: dict[str, object]) -> None:
        index: dict[str, object] = json.loads(path.read_text()) if path.exists() else {}
        index[session_id] = record
        path.write_text(json.dumps(index), encoding="utf-8")

    def files_of(self, session_id: str) -> list[Path]:
        return [
            self.sessions / session_id,
            self.sessions / f"{session_id}.jsonl",
            self.service / f"{session_id}.jsonl",
            self.legacy_logs / f"{session_id}.jsonl",
        ]

    def listed(self, path: Path) -> list[str]:
        return sorted(json.loads(path.read_text()))

    def delete(self, session_id: str) -> object:
        return session_log.delete_session(session_id, service_root=self.service)


@pytest.fixture
def stores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Stores:
    sessions = tmp_path / "home" / "sessions"
    sessions.mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(session_log, "_SESSIONS_DIR", sessions)
    monkeypatch.setattr(session_log, "_SESSION_INDEX", sessions / "index.json")
    monkeypatch.chdir(project)  # the legacy index and logs are cwd-relative
    return Stores(sessions, tmp_path / "home" / "service", project)


def test_delete_removes_every_trace_of_the_session_and_only_that_session(stores: Stores) -> None:
    stores.seed("doomed")
    stores.seed("bystander")

    result = stores.delete("doomed")

    assert getattr(result, "complete", False) is True
    assert not any(path.exists() for path in stores.files_of("doomed"))
    assert stores.listed(stores.canonical_index) == ["bystander"]
    assert stores.listed(stores.legacy_index) == ["bystander"]
    assert all(path.exists() for path in stores.files_of("bystander"))
    # The cassette sub-directory went with it, and the lease did not leave a
    # directory behind when it was released.
    assert not (stores.sessions / "doomed").exists()


def test_delete_of_an_unknown_session_succeeds_and_creates_nothing(stores: Stores) -> None:
    stores.seed("bystander")

    result = stores.delete("never-existed")

    assert getattr(result, "complete", False) is True
    assert not (stores.sessions / "never-existed").exists()
    assert stores.listed(stores.canonical_index) == ["bystander"]


def test_delete_refuses_the_session_this_process_has_open(stores: Stores) -> None:
    stores.seed("open-here")
    lease = SessionOwnerStore(stores.sessions).acquire("open-here", entrypoint="tui")
    try:
        with pytest.raises(SavedSessionBusyError, match="open in this terminal"):
            stores.delete("open-here")
        assert all(path.exists() for path in stores.files_of("open-here"))
        assert stores.listed(stores.canonical_index) == ["open-here"]
    finally:
        lease.release()


def test_delete_refuses_a_session_owned_by_another_live_terminal(stores: Stores) -> None:
    stores.seed("elsewhere")
    owners = SessionOwnerStore(stores.sessions)
    lease = owners.acquire("elsewhere", entrypoint="tui")
    try:
        payload = json.loads(owners.owner_path("elsewhere").read_text())
        # A record from another host cannot be verified dead, so it counts as live.
        payload.update(host="another-host", pid=424242, owner_id="remote-owner")
        owners.owner_path("elsewhere").write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(SavedSessionBusyError, match=r"another terminal \(pid 424242\)"):
            stores.delete("elsewhere")
        assert all(path.exists() for path in stores.files_of("elsewhere"))
    finally:
        lease.release()


def test_delete_refuses_a_session_whose_owner_record_cannot_be_read(stores: Stores) -> None:
    stores.seed("garbled")
    owner = SessionOwnerStore(stores.sessions).owner_path("garbled")
    owner.write_text("{not json", encoding="utf-8")

    with pytest.raises(SavedSessionBusyError):
        stores.delete("garbled")
    assert all(path.exists() for path in stores.files_of("garbled"))


def test_delete_takes_over_a_session_whose_owner_has_died(stores: Stores) -> None:
    stores.seed("orphaned")
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    owners = SessionOwnerStore(stores.sessions)
    lease = owners.acquire("orphaned", entrypoint="tui")
    payload = json.loads(owners.owner_path("orphaned").read_text())
    payload.update(pid=gone.pid, owner_id="dead-owner", process_start_token=None)
    owners.owner_path("orphaned").write_text(json.dumps(payload), encoding="utf-8")
    lease.release()  # the record belongs to "dead-owner" now, so this leaves it alone
    assert owners.inspect("orphaned").state == "recoverable"

    stores.delete("orphaned")

    assert not any(path.exists() for path in stores.files_of("orphaned"))


@pytest.mark.parametrize(
    "session_id",
    ["../victim", "a/b", "a\\b", " padded", "", ".hidden", "..", "x" * 200, "nul\x00byte"],
)
def test_delete_rejects_an_id_that_could_name_another_path(stores: Stores, session_id: str) -> None:
    stores.seed("victim")
    (stores.sessions.parent / "victim").mkdir()
    (stores.sessions.parent / "victim" / "keep.txt").write_text("keep", encoding="utf-8")

    with pytest.raises(SavedSessionError):
        stores.delete(session_id)

    assert (stores.sessions.parent / "victim" / "keep.txt").exists()
    assert all(path.exists() for path in stores.files_of("victim"))


def test_a_tampered_index_record_cannot_redirect_the_deletion(stores: Stores) -> None:
    outside = stores.project.parent / "outside"
    outside.mkdir()
    (outside / "precious.jsonl").write_text("data", encoding="utf-8")
    stores.seed("tampered")
    for index_path in (stores.canonical_index, stores.legacy_index):
        index = json.loads(index_path.read_text())
        index["tampered"]["log_path"] = str(outside / "precious.jsonl")
        index_path.write_text(json.dumps(index), encoding="utf-8")

    stores.delete("tampered")

    assert (outside / "precious.jsonl").read_text() == "data"
    assert not any(path.exists() for path in stores.files_of("tampered"))


def test_a_symlinked_session_directory_is_unlinked_not_followed(stores: Stores) -> None:
    outside = stores.project.parent / "elsewhere-dir"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    (stores.sessions / "linked").symlink_to(outside, target_is_directory=True)

    stores.delete("linked")

    assert not (stores.sessions / "linked").exists()
    assert not (stores.sessions / "linked").is_symlink()
    assert (outside / "keep.txt").read_text() == "keep"


def test_a_failed_index_update_removes_nothing_and_frees_the_lease(
    stores: Stores, monkeypatch: pytest.MonkeyPatch
) -> None:
    stores.seed("kept")

    def broken(_mutator: object) -> dict[str, dict[str, object]]:
        raise OSError("disk full")

    monkeypatch.setattr(session_log, "_mutate_index", broken)
    with pytest.raises(SavedSessionError, match="cannot update the session index"):
        stores.delete("kept")
    monkeypatch.undo()

    assert all(path.exists() for path in stores.files_of("kept"))
    # The lease was released, so the session can still be opened or deleted.
    SessionOwnerStore(stores.sessions).acquire("kept", entrypoint="tui").release()


def test_files_that_cannot_be_removed_are_reported_after_the_session_left_the_index(
    stores: Stores, monkeypatch: pytest.MonkeyPatch
) -> None:
    stores.seed("stubborn")
    real_rmtree = shutil.rmtree

    def refuse_cassette(path: str | Path, *args: object, **kwargs: object) -> None:
        if Path(path).name == "cassette":
            raise PermissionError("busy")
        real_rmtree(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(shutil, "rmtree", refuse_cassette)

    result = stores.delete("stubborn")

    assert getattr(result, "complete", True) is False
    leftovers = getattr(result, "leftovers", ())
    assert any(str(path).endswith("cassette") for path in leftovers)
    # The user's list is already right even though disk space remains.
    assert stores.listed(stores.canonical_index) == []
    assert stores.listed(stores.legacy_index) == []


def test_delete_does_not_resurrect_the_session_directory_when_the_lease_is_released(
    stores: Stores,
) -> None:
    stores.seed("once")
    stores.delete("once")
    stores.delete("once")  # idempotent: a second delete finds nothing and adds nothing
    # Only the index and its lock remain: no ``once/`` and no ``once.jsonl``.
    assert sorted(path.name for path in stores.sessions.iterdir()) == ["index.json", "index.lock"]
