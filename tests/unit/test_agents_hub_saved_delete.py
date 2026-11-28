"""Ctrl+X on a saved session in the agents hub's History tab.

Background agents already moved to recoverable trash on Ctrl+X (PRD-208). Saved
foreground sessions, the old ``sessions list``, had no delete at all. They get
one that asks first, because it cannot be undone.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from rich.console import Console

from agenthicc.background import BackgroundStore, BackgroundSupervisor, SessionStatus
from agenthicc.background.settings import AgentsHubSettings
from agenthicc.sessions import SavedSessionBusyError, SavedSessionDeletion
from agenthicc.tui.cbreak_reader import Key
from agenthicc.tui.conversation_store import AppState
from agenthicc.tui.input.unified_session import UnifiedInputSession
from agenthicc.tui.runtime import session_log
from agenthicc.tui.runtime.commands import CommandBus
from agenthicc.tui.workspace.agents_hub import AgentsHub, Tab
from agenthicc.tui.workspace.agents_hub.model import SavedSession
from agenthicc.tui.workspace.agents_hub.overlay import AgentsHubOverlay
from agenthicc.tui.workspace.agents_hub.prefs import HubPrefs
from agenthicc.tui.workspace.agents_hub.sources import HubSources
from agenthicc.tui.workspace.overlay import OverlayHost
from tests.unit.test_agents_hub import NOW, _create, _open, _text

pytestmark = pytest.mark.unit


def _saved(*ids: str) -> Callable[[], list[SavedSession]]:
    records = [
        SavedSession(sid, cwd="/work/app", title=f"Saved {sid}", last_used=NOW - 60 * n)
        for n, sid in enumerate(ids)
    ]
    return lambda: list(records)


class _Recorder:
    """A deleter that records what it was asked and answers as told."""

    def __init__(
        self,
        outcome: SavedSessionDeletion | Exception | None = None,
    ) -> None:
        self.outcome = outcome
        self.calls: list[str] = []

    def __call__(self, session_id: str) -> SavedSessionDeletion:
        self.calls.append(session_id)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome or SavedSessionDeletion(session_id)


@pytest.fixture
def store(tmp_path: Path) -> BackgroundStore:
    return BackgroundStore(tmp_path / "background")


async def _history(
    store: BackgroundStore, tmp_path: Path, sources: HubSources, **kwargs: object
) -> AgentsHub:
    hub = await _open(store, tmp_path, tab=Tab.HISTORY, sources=sources, **kwargs)  # type: ignore[arg-type]
    await hub.settle()
    return hub


async def test_ctrl_x_on_a_saved_row_asks_first_and_cancelling_deletes_nothing(
    store: BackgroundStore, tmp_path: Path
) -> None:
    deleter = _Recorder()
    hub = await _history(
        store, tmp_path, HubSources(saved=_saved("alpha", "beta"), delete_saved=deleter)
    )
    try:
        hub._selected_key = "saved:alpha"
        hub.handle_key(Key.CTRL_X, "")

        choice = hub._choice
        assert choice is not None and choice.kind == "saved_delete"
        assert choice.options == ("Delete", "Cancel")
        assert "Cannot be undone" in choice.label and "Saved alpha" in choice.label
        assert deleter.calls == []  # asking is not deleting

        hub.handle_key(Key.ESC, "")
        await hub.settle()
        assert hub._choice is None and deleter.calls == []
        assert {"saved:alpha", "saved:beta"} <= {row.key for row in hub.rows}

        hub.handle_key(Key.CTRL_X, "")  # ask again, then pick Cancel explicitly
        hub.handle_key(Key.RIGHT, "")
        hub.handle_key(Key.ENTER, "")
        await hub.settle()
        assert deleter.calls == []
    finally:
        await hub.stop()


async def test_the_confirmation_fits_one_line_with_its_options_on_a_narrow_screen(
    store: BackgroundStore, tmp_path: Path
) -> None:
    long_title = "An extremely long session title that would push the options off screen"
    sources = HubSources(
        saved=lambda: [SavedSession("alpha", cwd="/w", title=long_title)],
        delete_saved=_Recorder(),
    )
    hub = await _history(store, tmp_path, sources)
    try:
        hub._selected_key = "saved:alpha"
        hub.handle_key(Key.CTRL_X, "")
        assert hub._choice is not None
        label = hub._choice.label
        assert long_title not in label and "…" in label
        # label + both options must fit 80 columns so Delete/Cancel stay visible
        assert len(f" {label} [Delete]  Cancel ") <= 80
    finally:
        await hub.stop()


async def test_confirming_deletes_the_session_and_the_row_leaves_the_list(
    store: BackgroundStore, tmp_path: Path
) -> None:
    deleter = _Recorder()
    ids = ["alpha", "beta", "gamma"]
    live = list(ids)

    def saved() -> list[SavedSession]:
        return [SavedSession(sid, cwd="/w", title=f"Saved {sid}") for sid in live]

    def delete(session_id: str) -> SavedSessionDeletion:
        live.remove(session_id)
        return deleter(session_id)

    hub = await _history(store, tmp_path, HubSources(saved=saved, delete_saved=delete))
    try:
        hub._selected_key = "saved:beta"
        hub.handle_key(Key.CTRL_X, "")
        hub.handle_key(Key.ENTER, "")  # Delete is the first option
        await hub.settle()

        assert deleter.calls == ["beta"]
        keys = [row.key for row in hub.rows]
        assert "saved:beta" not in keys and {"saved:alpha", "saved:gamma"} <= set(keys)
        assert hub.notice == "Deleted saved session Saved beta."
        assert hub.selected_row() is not None  # selection moved to a neighbour
    finally:
        await hub.stop()


async def test_a_session_open_elsewhere_is_refused_and_stays_listed(
    store: BackgroundStore, tmp_path: Path
) -> None:
    deleter = _Recorder(SavedSessionBusyError("it is open in another terminal (pid 7)"))
    hub = await _history(store, tmp_path, HubSources(saved=_saved("alpha"), delete_saved=deleter))
    try:
        hub._selected_key = "saved:alpha"
        hub.handle_key(Key.CTRL_X, "")
        hub.handle_key(Key.ENTER, "")
        await hub.settle()

        assert deleter.calls == ["alpha"]
        assert hub.notice == "Delete failed: Saved alpha: it is open in another terminal (pid 7)"
        assert "saved:alpha" in {row.key for row in hub.rows}
    finally:
        await hub.stop()


async def test_leftover_files_are_reported_but_the_row_is_gone(
    store: BackgroundStore, tmp_path: Path
) -> None:
    deleter = _Recorder(
        SavedSessionDeletion("alpha", ("/home/u/.agenthicc/sessions/alpha/cassette",))
    )
    live = ["alpha"]

    def saved() -> list[SavedSession]:
        return [SavedSession(sid, cwd="/w", title="Saved alpha") for sid in live]

    def delete(session_id: str) -> SavedSessionDeletion:
        live.clear()
        return deleter(session_id)

    hub = await _history(store, tmp_path, HubSources(saved=saved, delete_saved=delete))
    try:
        hub._selected_key = "saved:alpha"
        hub.handle_key(Key.CTRL_X, "")
        hub.handle_key(Key.ENTER, "")
        await hub.settle()

        assert "1 file(s) remain on disk" in hub.notice and "cassette" in hub.notice
        assert "saved:alpha" not in {row.key for row in hub.rows}
    finally:
        await hub.stop()


async def test_a_hub_without_a_saved_session_store_says_so_instead_of_failing(
    store: BackgroundStore, tmp_path: Path
) -> None:
    hub = await _history(store, tmp_path, HubSources(saved=_saved("alpha")))
    try:
        hub._selected_key = "saved:alpha"
        hub.handle_key(Key.CTRL_X, "")
        hub.handle_key(Key.ENTER, "")
        await hub.settle()
        assert hub.notice.startswith("Delete failed: Saved alpha: ")
        assert "no saved-session store" in hub.notice
    finally:
        await hub.stop()


async def test_ctrl_x_on_an_agent_still_trashes_it_and_never_asks_about_saved_rows(
    store: BackgroundStore, tmp_path: Path
) -> None:
    _create(store, "auth", SessionStatus.COMPLETED, 1_200, title="Refactor auth")
    deleter = _Recorder()
    hub = await _history(store, tmp_path, HubSources(saved=_saved("alpha"), delete_saved=deleter))
    try:
        hub._selected_key = "session:auth"
        assert "saved" not in hub.conditions()
        hub.handle_key(Key.CTRL_X, "")
        await hub.settle()
        assert hub._choice is None and deleter.calls == []
        assert store.get("auth", include_deleted=True).status is SessionStatus.DELETED
        assert "alpha" not in "".join(deleter.calls)
    finally:
        await hub.stop()


async def test_marked_agents_are_not_deleted_by_ctrl_x_on_a_saved_row(
    store: BackgroundStore, tmp_path: Path
) -> None:
    _create(store, "auth", SessionStatus.COMPLETED, 1_200, title="Refactor auth")
    hub = await _history(
        store, tmp_path, HubSources(saved=_saved("alpha"), delete_saved=_Recorder())
    )
    try:
        hub._selected_key = "session:auth"
        hub.handle_key(Key.CHAR, "v")  # mark the agent
        assert hub.marked_ids == {"auth"}
        hub._selected_key = "saved:alpha"
        hub.handle_key(Key.CTRL_X, "")
        await hub.settle()

        choice = hub._choice
        assert choice is not None and choice.kind == "saved_delete"
        assert store.get("auth").status is SessionStatus.COMPLETED
    finally:
        await hub.stop()


async def test_the_footer_offers_delete_on_a_saved_row_only(
    store: BackgroundStore, tmp_path: Path
) -> None:
    hub = await _history(
        store, tmp_path, HubSources(saved=_saved("alpha"), delete_saved=_Recorder())
    )
    try:
        hub._selected_key = "saved:alpha"
        assert "Ctrl+X delete" in _text(hub, width=140)
        assert hub.conditions() >= {"saved", "row"}
    finally:
        await hub.stop()


async def test_deleting_through_the_real_stores_removes_the_files_and_the_list_entry(
    store: BackgroundStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions = tmp_path / "home" / "sessions"
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setattr(session_log, "_SESSIONS_DIR", sessions)
    monkeypatch.setattr(session_log, "_SESSION_INDEX", sessions / "index.json")
    index: dict[str, dict[str, object]] = {}
    for sid in ("alpha", "beta"):
        (sessions / sid).mkdir(parents=True)
        (sessions / sid / "conversation.jsonl").write_text("{}\n", encoding="utf-8")
        index[sid] = {"cwd": str(project), "last_active": 1.0}
    (sessions / "index.json").write_text(json.dumps(index), encoding="utf-8")

    def saved() -> list[SavedSession]:
        data = json.loads((sessions / "index.json").read_text())
        return [SavedSession(sid, cwd=str(project), title=f"Saved {sid}") for sid in data]

    def delete(session_id: str) -> SavedSessionDeletion:
        return session_log.delete_session(session_id, service_root=tmp_path / "service")

    hub = await _history(store, tmp_path, HubSources(saved=saved, delete_saved=delete))
    try:
        hub._selected_key = "saved:alpha"
        hub.handle_key(Key.CTRL_X, "")
        hub.handle_key(Key.CHAR, "y")
        await hub.settle()

        assert not (sessions / "alpha").exists() and (sessions / "beta").exists()
        assert sorted(json.loads((sessions / "index.json").read_text())) == ["beta"]
        assert [row.key for row in hub.rows if row.key.startswith("saved:")] == ["saved:beta"]
    finally:
        await hub.stop()


async def test_ctrl_x_reaches_the_hub_through_the_session_overlay_not_the_editor_chord(
    store: BackgroundStore, tmp_path: Path
) -> None:
    """In a session Ctrl+X is also the composer's external-editor chord."""
    state = AppState.create()
    host = OverlayHost(state)
    session = UnifiedInputSession(state, CommandBus(), overlay_host=host)
    hub = AgentsHub(
        Console(width=120, color_system=None),
        store=store,
        supervisor=BackgroundSupervisor(store),
        settings=AgentsHubSettings(),
        sources=HubSources(saved=_saved("alpha"), delete_saved=_Recorder()),
        app_state=state,
        prefs=HubPrefs(path=tmp_path / "hub-prefs.json"),
        tab=Tab.HISTORY,
        cwd=tmp_path,
        in_session=True,
        clock=lambda: NOW,
    )
    host.show(
        AgentsHubOverlay(
            hub, on_close=host.hide, on_result=lambda _r: None, request_redraw=lambda: None
        )
    )
    try:
        # The overlay's own serve() task loads the rows; wait for the row, not a fixed time.
        for _ in range(150):
            if "saved:alpha" in {row.key for row in hub.rows}:
                break
            await asyncio.sleep(0.02)
        assert "saved:alpha" in {row.key for row in hub.rows}
        hub._selected_key = "saved:alpha"

        await session._dispatch(Key.CTRL_X, "")

        assert hub._choice is not None and hub._choice.kind == "saved_delete"
        assert session._chord is None  # the key never became an editor chord
    finally:
        host.hide()
        await asyncio.sleep(0.05)
