"""Bounded asynchronous services used by the agents hub (AGX-05)."""

from __future__ import annotations

import asyncio
import inspect
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Awaitable, Callable, Literal

from .deletion import DeleteResult
from .inbox import BackgroundInboxItem, BackgroundInteractionInbox
from .index import SessionFilter, SessionOrder
from .input_inbox import BackgroundInput
from .maintenance import MaintenanceOutcome, MaintenanceScheduler, MaintenanceTrigger
from .model import BackgroundSession, LaunchSpec
from .store import BackgroundStore, BackgroundWindow
from .supervisor import BackgroundSupervisor


def _redacted_error(exc: Exception) -> str:
    """Return a bounded operation error with credential-shaped values masked."""

    from agenthicc.tui.runtime.session_export import _Redactor

    value = _Redactor().value(f"{type(exc).__name__}: {exc}", "message")
    return str(value)[:2_000]


@dataclass(frozen=True)
class ManagerOperationResult:
    """Structured completion state for an asynchronous manager operation."""

    operation_id: str
    target_id: str | None
    phase: str
    ok: bool
    category: str = ""
    message: str = ""
    value: object | None = None


class AgentsService:
    """Serialize blocking registry/process work behind one bounded adapter.

    The service owns its executor and every submitted operation is awaited by
    its caller.  It is deliberately client-neutral: the CLI can continue to
    use synchronous store/supervisor APIs while the interactive manager uses
    this boundary to keep terminal input and Rich rendering on the event loop.
    """

    def __init__(
        self,
        store: BackgroundStore,
        supervisor: BackgroundSupervisor,
        *,
        max_workers: int = 4,
        poll_interval_s: float = 5.0,
    ) -> None:
        if max_workers < 1:
            raise ValueError("max_workers must be at least 1")
        self.store = store
        self.supervisor = supervisor
        self.inbox = BackgroundInteractionInbox(store)
        self._poll_interval_s = poll_interval_s
        self._scheduler: MaintenanceScheduler | None = None
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="agenthicc-background-manager",
        )
        self._closed = False

    async def _run_blocking(
        self,
        function: Callable[..., object],
        *args: object,
        **kwargs: object,
    ) -> object:
        if self._closed:
            raise RuntimeError("agents service is closed")
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, lambda: function(*args, **kwargs))

    async def window_async(
        self,
        query_filter: SessionFilter,
        *,
        order: SessionOrder = SessionOrder.REGISTRY,
        offset: int = 0,
        limit: int = 25,
    ) -> BackgroundWindow:
        """Read one window of a listing off the event loop."""

        value = await self._run_blocking(
            self.store.query_window, query_filter, order=order, offset=offset, limit=limit
        )
        if not isinstance(value, BackgroundWindow):
            raise TypeError("background store returned an invalid window")
        return value

    async def select_async(
        self,
        query_filter: SessionFilter,
        *,
        order: SessionOrder = SessionOrder.REGISTRY,
        limit: int | None = None,
    ) -> list[BackgroundSession]:
        """Read every matching session (or the first *limit*) off the event loop."""

        value = await self._run_blocking(self.store.select, query_filter, order=order, limit=limit)
        if not isinstance(value, list) or not all(
            isinstance(item, BackgroundSession) for item in value
        ):
            raise TypeError("background store returned an invalid session list")
        return value

    async def count_async(self, query_filter: SessionFilter) -> int:
        """Count matching sessions off the event loop."""

        value = await self._run_blocking(self.store.count, query_filter)
        if not isinstance(value, int):
            raise TypeError("background store returned an invalid count")
        return value

    async def queue_positions_async(self) -> dict[str, int]:
        """Read advisory queue positions off the TUI event loop."""

        try:
            value = await self._run_blocking(self.supervisor.queue_positions)
        except AttributeError:
            # Compatibility for supervisors injected by older embedders.
            return {}
        if not isinstance(value, dict) or not all(
            isinstance(key, str) and isinstance(position, int) and not isinstance(position, bool)
            for key, position in value.items()
        ):
            raise TypeError("background supervisor returned invalid queue positions")
        return value

    async def run_blocking(
        self,
        function: Callable[..., object],
        *args: object,
        **kwargs: object,
    ) -> object:
        """Run an injected compatibility callback on the bounded adapter."""

        return await self._run_blocking(function, *args, **kwargs)

    @property
    def scheduler(self) -> MaintenanceScheduler:
        """The due-driven maintenance state this service keeps between passes."""

        if self._scheduler is None:
            self._scheduler = MaintenanceScheduler(
                self.supervisor, poll_interval_s=self._poll_interval_s
            )
        return self._scheduler

    async def maintain_async(self, trigger: MaintenanceTrigger) -> MaintenanceOutcome:
        """Run one maintenance pass off the event loop (AGX-04).

        Cadence and single-flight ownership belong to the agents hub.
        """

        value = await self._run_blocking(self.scheduler.run, trigger)
        if not isinstance(value, MaintenanceOutcome):
            raise TypeError("background maintenance returned an invalid outcome")
        return value

    async def _invoke(
        self,
        target_id: str | None,
        method: Callable[..., object],
        *args: object,
        **kwargs: object,
    ) -> ManagerOperationResult:
        operation_id = uuid.uuid4().hex
        try:
            value = await self._run_blocking(method, *args, **kwargs)
            return ManagerOperationResult(
                operation_id=operation_id,
                target_id=target_id,
                phase="completed",
                ok=True,
                value=value,
            )
        except Exception as exc:  # noqa: BLE001
            return ManagerOperationResult(
                operation_id=operation_id,
                target_id=target_id,
                phase="failed",
                ok=False,
                category=type(exc).__name__,
                message=_redacted_error(exc),
            )

    async def approve_async(self, session_id: str, decision: bool) -> ManagerOperationResult:
        """Resolve an approval recorded before the operator inbox (no inbox item)."""
        return await self._invoke(session_id, self.supervisor.approve, session_id, decision)

    async def cancel_async(self, session_id: str) -> ManagerOperationResult:
        return await self._invoke(session_id, self.supervisor.cancel, session_id)

    async def archive_async(self, session_id: str) -> ManagerOperationResult:
        return await self._invoke(session_id, self.supervisor.archive, session_id)

    async def restore_async(self, session_id: str) -> ManagerOperationResult:
        return await self._invoke(session_id, self.supervisor.restore_deleted, session_id)

    async def resume_async(self, session_id: str) -> ManagerOperationResult:
        """Resume in the background, as ``agenthicc agents resume`` does (PRD-219)."""
        return await self._invoke(session_id, self.supervisor.resume, session_id)

    async def retry_async(self, session_id: str) -> ManagerOperationResult:
        """Retry as a new linked session, as ``agenthicc agents retry`` does (AGI-04)."""
        return await self._invoke(session_id, self.supervisor.retry, session_id)

    async def priority_async(self, session_id: str, priority: str) -> ManagerOperationResult:
        return await self._invoke(session_id, self.supervisor.set_priority, session_id, priority)

    async def rename_async(self, session_id: str, title: str) -> ManagerOperationResult:
        return await self._invoke(session_id, self.store.rename, session_id, title)

    async def labels_async(
        self, session_id: str, labels: tuple[str, ...]
    ) -> ManagerOperationResult:
        return await self._invoke(session_id, self.store.set_labels, session_id, labels)

    async def submit_async(
        self,
        *,
        intent: str,
        cwd: str,
        workflow_name: str = "",
        title: str = "",
        mode_name: str | None = None,
        config_path: str | None = None,
        set_overrides: tuple[str, ...] = (),
        set_secret_overrides: tuple[str, ...] = (),
        dangerously_skip_permissions: bool = False,
        effort: str = "",
    ) -> ManagerOperationResult:
        """Start a background agent, as ``agenthicc run --background`` does."""
        return await self._invoke(
            None,
            self.supervisor.submit,
            intent=intent,
            workflow_name=workflow_name,
            title=title,
            cwd=cwd,
            mode_name=mode_name,
            launch=LaunchSpec(
                config_path=config_path,
                set_overrides=set_overrides,
                set_secret_overrides=set_secret_overrides,
                dangerously_skip_permissions=dangerously_skip_permissions,
                effort=effort,
            ),
        )

    async def prepare_inbox_async(self) -> None:
        """Create the operator inbox database off the event loop."""
        await self._run_blocking(self.inbox.prepare)

    async def inbox_list_async(self, **kwargs: object) -> tuple[BackgroundInboxItem, ...]:
        value = await self._run_blocking(self.inbox.list_items, **kwargs)
        if not isinstance(value, tuple) or not all(
            isinstance(item, BackgroundInboxItem) for item in value
        ):
            raise TypeError("background inbox returned an invalid item list")
        return value

    async def inbox_respond_async(
        self,
        item_id: str,
        response: dict[str, object],
        *,
        expected_version: int,
        idempotency_key: str,
    ) -> ManagerOperationResult:
        return await self._invoke(
            item_id,
            self.inbox.respond,
            item_id,
            response,
            expected_version=expected_version,
            idempotency_key=idempotency_key,
        )

    async def inbox_close_expired_async(
        self, item_id: str, status: Literal["delivered", "rejected"], reason: str
    ) -> ManagerOperationResult:
        """Close an expired question, answered late or dismissed (AGI-02)."""
        return await self._invoke(item_id, self.inbox.close_expired, item_id, status, reason)

    async def inbox_expire_async(
        self,
        item_id: str,
        *,
        expected_version: int,
        idempotency_key: str,
        reason: str = "expired by operator",
    ) -> ManagerOperationResult:
        return await self._invoke(
            item_id,
            self.inbox.expire,
            item_id,
            expected_version=expected_version,
            idempotency_key=idempotency_key,
            reason=reason,
        )

    async def enqueue_input_async(
        self,
        session_id: str,
        text: str,
        *,
        expected_attempt: int,
        expected_lease_token: str,
        message_id: str,
    ) -> ManagerOperationResult:
        result = await self._invoke(
            session_id,
            self.supervisor.enqueue_input_or_recover,
            session_id,
            text,
            expected_attempt=expected_attempt,
            expected_lease_token=expected_lease_token,
            message_id=message_id,
        )
        if result.ok and not isinstance(result.value, BackgroundInput):
            return ManagerOperationResult(
                operation_id=result.operation_id,
                target_id=session_id,
                phase="failed",
                ok=False,
                category="invalid_receipt",
                message="Background input service returned an invalid receipt",
            )
        return result

    async def pin_async(self, session_id: str, pinned: bool) -> ManagerOperationResult:
        operation_id = uuid.uuid4().hex
        try:
            updated = await self._run_blocking(self.store.update, session_id, pinned=pinned)
            return ManagerOperationResult(
                operation_id=operation_id,
                target_id=session_id,
                phase="completed",
                ok=True,
                value=updated,
            )
        except Exception as exc:  # noqa: BLE001
            return ManagerOperationResult(
                operation_id=operation_id,
                target_id=session_id,
                phase="failed",
                ok=False,
                category=type(exc).__name__,
                message=_redacted_error(exc),
            )

    async def attach_prepare_async(self, session_id: str) -> ManagerOperationResult:
        """Validate one exact attach target without handing it off yet."""

        operation_id = uuid.uuid4().hex
        try:
            value = await self._run_blocking(self.store.get, session_id, include_deleted=True)
            if not isinstance(value, BackgroundSession):
                raise TypeError("background store returned an invalid session")
            if value.status.value == "deleted":
                raise ValueError("deleted background sessions cannot be attached")
            return ManagerOperationResult(
                operation_id=operation_id,
                target_id=session_id,
                phase="validated",
                ok=True,
                value=value,
            )
        except Exception as exc:  # noqa: BLE001
            return ManagerOperationResult(
                operation_id=operation_id,
                target_id=session_id,
                phase="failed",
                ok=False,
                category=type(exc).__name__,
                message=_redacted_error(exc),
            )

    async def delete_async(
        self,
        session_ids: tuple[str, ...],
        *,
        operation_id: str,
        requested_by: str = "agents",
        progress: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> DeleteResult:
        try:
            delete_async = self.supervisor.delete_async
        except AttributeError:
            delete_async = None
        if callable(delete_async):
            value = delete_async(
                session_ids,
                operation_id=operation_id,
                requested_by=requested_by,
                progress=progress,
            )
            if inspect.isawaitable(value):
                result = await value
            else:
                result = value
            if isinstance(result, DeleteResult):
                return result

        # Legacy/custom supervisors are isolated from the event loop as one
        # bounded operation and retain the existing exact-target contract.
        def fallback() -> DeleteResult:
            deleted: list[str] = []
            failures = []
            for session_id in session_ids:
                try:
                    self.supervisor.delete(session_id)
                except Exception as exc:  # noqa: BLE001
                    from .deletion import DeleteFailure

                    failures.append(
                        DeleteFailure(
                            session_id=session_id,
                            code="delete_failed",
                            message=f"{type(exc).__name__}: {exc}",
                        )
                    )
                else:
                    deleted.append(session_id)
            return DeleteResult(
                operation_id=operation_id,
                deleted=tuple(deleted),
                failures=tuple(failures),
            )

        fallback_result = await self._run_blocking(fallback)
        assert isinstance(fallback_result, DeleteResult)
        return fallback_result

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._executor.shutdown(wait=False, cancel_futures=True)
