"""Model-facing file tools confined to a runner-owned authoring root."""

from __future__ import annotations

import asyncio
import os
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath, PureWindowsPath
from threading import Lock
from typing import Literal

from lauren_ai._tools import tool

from agenthicc.runners.process_lease import directory_fsync
from agenthicc.tools.capabilities import ToolCapability, tool_read, tool_write
from agenthicc.tools.sandbox import WorkspaceView
from agenthicc.tools.workspace_access import current_workspace_access

__all__ = ["make_scoped_editor_tools", "make_scoped_reader_tools", "make_scoped_writer_tools"]

_RESERVED_NAMES = frozenset(
    {".agenthicc-pending.json", ".agenthicc-manifest.json", "manifest.json"}
)
_NOFOLLOW: int = getattr(os, "O_NOFOLLOW", 0)
_BYTECODE_SUFFIXES = (".pyc", ".pyo")

#: The access a scoped tool requests from the session's workspace policy.
_Operation = Literal["read", "list", "write", "delete"]


class _ScopedFileError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _relative_parts(value: str) -> tuple[str, ...]:
    if not isinstance(value, str) or not value or len(value) > 512 or "\x00" in value:
        raise _ScopedFileError("invalid_path", "Use a non-empty relative path")
    relative = PurePosixPath(value)
    if relative.is_absolute() or PureWindowsPath(value).drive or value.startswith("\\"):
        raise _ScopedFileError("absolute_path", "Use a path relative to the authoring root")
    if ".." in relative.parts:
        raise _ScopedFileError("path_traversal", "Parent path components are forbidden")
    if (
        not relative.parts
        or relative.as_posix() != value
        or any(char in value for char in '\\:<>"|?*')
        or any(part.endswith((".", " ")) for part in relative.parts)
    ):
        raise _ScopedFileError("invalid_path", "Use normalized relative POSIX separators")
    if any(part.casefold() in _RESERVED_NAMES for part in relative.parts):
        raise _ScopedFileError("runner_metadata", "Runner-owned metadata cannot be addressed")
    return relative.parts


def _error(exc: OSError | ValueError) -> dict[str, object]:
    code = exc.code if isinstance(exc, _ScopedFileError) else "file_error"
    return {"ok": False, "code": code, "error": str(exc)[:1000]}


class _ScopedFiles:
    def __init__(
        self,
        root: Path,
        *,
        suffixes: frozenset[str],
        max_file_bytes: int,
        max_files: int,
        verify_owner: Callable[[], object] | None,
        protected: frozenset[str] = frozenset(),
    ) -> None:
        self.root = root.absolute()
        self.view = WorkspaceView(self.root)
        self.suffixes = suffixes
        self.max_file_bytes = max_file_bytes
        self.max_files = max_files
        self.verify_owner = verify_owner
        # Relative paths this scope refuses to delete (a package's entry point).
        self.protected = tuple(_relative_parts(item) for item in sorted(protected))
        self.write_lock = Lock()

    def parts(self, value: str, *, directory: bool = False) -> tuple[str, ...]:
        parts = _relative_parts(value)
        if not directory and PurePosixPath(parts[-1]).suffix not in self.suffixes:
            raise _ScopedFileError(
                "invalid_suffix", "This file suffix is outside the authoring scope"
            )
        return parts

    async def authorize(
        self,
        parts: tuple[str, ...],
        operation: _Operation,
        tool_name: str,
    ) -> None:
        policy = current_workspace_access()
        if policy is not None:
            path = self.root.joinpath(*parts)
            capability = (
                ToolCapability.WRITE if operation in {"write", "delete"} else ToolCapability.READ
            )
            await policy.authorize(
                path,
                operation=operation,
                tool_name=tool_name,
                capabilities=frozenset({capability.value}),
                tool_input={"path": str(path)},
                protect_extensions=False,
            )

    def check_root(self) -> None:
        if self.root.resolve() != self.root or not self.root.is_dir():
            raise _ScopedFileError("symlink", "The authoring root must be a canonical directory")
        global_root = Path.home().resolve() / ".agenthicc"
        if self.root.is_relative_to(global_root) or self.root.is_relative_to(global_root.resolve()):
            raise _ScopedFileError("outside_workspace", "User-global paths cannot be authored")
        if self.verify_owner is not None:
            self.verify_owner()

    def _directory(self, parts: tuple[str, ...], *, create: bool) -> Path:
        self.check_root()
        current = self.root
        for part in parts:
            current /= part
            if create:
                current.mkdir(exist_ok=True)
            mode = current.lstat().st_mode
            if stat.S_ISLNK(mode):
                raise _ScopedFileError("symlink", f"Directory component is a symlink: {part}")
            if not stat.S_ISDIR(mode):
                raise _ScopedFileError("invalid_path", f"Path component is a file: {part}")
        if self.view.resolve(current) != current:
            raise _ScopedFileError("symlink", "Directory changed while checking the authoring path")
        return current

    def _target(
        self, parts: tuple[str, ...], *, create: bool
    ) -> tuple[Path, os.stat_result | None]:
        path = self._directory(parts[:-1], create=create) / parts[-1]
        try:
            info = path.lstat()
        except FileNotFoundError:
            return path, None
        if stat.S_ISLNK(info.st_mode):
            raise _ScopedFileError("symlink", f"File is a symlink: {parts[-1]}")
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise _ScopedFileError("invalid_path", "File must be a regular, unlinked candidate")
        return path, info

    def _size(self, size: int) -> None:
        if size > self.max_file_bytes:
            raise _ScopedFileError("file_too_large", f"File exceeds {self.max_file_bytes} bytes")

    def _read_bytes(self, path: Path, expected: os.stat_result) -> bytes:
        self._size(expected.st_size)
        descriptor = os.open(path, os.O_RDONLY | _NOFOLLOW)
        with os.fdopen(descriptor, "rb") as stream:
            opened = os.fstat(descriptor)
            if not os.path.samestat(opened, expected) or opened.st_nlink != 1:
                raise _ScopedFileError("stale_path", "File changed before it could be read")
            data = stream.read(self.max_file_bytes + 1)
        self._size(len(data))
        return data

    def read(self, parts: tuple[str, ...]) -> str:
        path, info = self._target(parts, create=False)
        if info is None:
            raise _ScopedFileError("missing_file", "The candidate file does not exist")
        return self._read_bytes(path, info).decode("utf-8")

    def _check_count(self) -> None:
        count = 0
        for _, _, names in os.walk(self.root, followlinks=False):
            count += sum(name.casefold() not in _RESERVED_NAMES for name in names)
            if count >= self.max_files:
                raise _ScopedFileError(
                    "file_limit", f"Authoring root allows {self.max_files} files"
                )

    def write(self, parts: tuple[str, ...], content: str, *, append: bool) -> int:
        data = content.encode("utf-8")
        written = len(data)
        self._size(written)
        with self.write_lock:
            path, info = self._target(parts, create=not append)
            parent_before = path.parent.lstat()
            if append:
                if info is None:
                    raise _ScopedFileError("missing_file", "The candidate file does not exist")
                data = self._read_bytes(path, info) + data
                self._size(len(data))
            elif info is None:
                self._check_count()
            self._install(parts, path, info, parent_before, data)
        return written

    def _unchanged(
        self,
        parts: tuple[str, ...],
        path: Path,
        info: os.stat_result | None,
        parent_before: os.stat_result,
    ) -> bool:
        """Return whether the candidate is still the one this operation inspected."""
        _, latest = self._target(parts, create=False)
        if not os.path.samestat(parent_before, path.parent.lstat()):
            return False
        if latest is None or info is None:
            return latest is None and info is None
        return (
            os.path.samestat(latest, info)
            and latest.st_mtime_ns == info.st_mtime_ns
            and latest.st_size == info.st_size
        )

    def _install(
        self,
        parts: tuple[str, ...],
        path: Path,
        info: os.stat_result | None,
        parent_before: os.stat_result,
        data: bytes,
    ) -> None:
        """Atomically install *data* at *path* unless the candidate changed meanwhile."""
        descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        temporary_path = Path(temporary)
        try:
            with os.fdopen(descriptor, "wb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            if not self._unchanged(parts, path, info, parent_before):
                raise _ScopedFileError("stale_path", "Candidate changed while writing")
            os.replace(temporary_path, path)
            directory_fsync(path.parent)
        finally:
            temporary_path.unlink(missing_ok=True)

    def replace(
        self, parts: tuple[str, ...], old: str, new: str, *, replace_all: bool
    ) -> tuple[int, int]:
        """Replace *old* with *new* in one file; return (replacements, file bytes)."""
        if not old:
            raise _ScopedFileError("invalid_edit", "The text to replace must not be empty")
        if old == new:
            raise _ScopedFileError("invalid_edit", "The replacement is identical to the text")
        with self.write_lock:
            path, info = self._target(parts, create=False)
            if info is None:
                raise _ScopedFileError("missing_file", "The candidate file does not exist")
            parent_before = path.parent.lstat()
            text = self._read_bytes(path, info).decode("utf-8")
            found = text.count(old)
            if found == 0:
                raise _ScopedFileError(
                    "text_not_found",
                    "The text to replace does not occur in the file; read the file and "
                    "copy the exact text, including whitespace",
                )
            if found > 1 and not replace_all:
                raise _ScopedFileError(
                    "ambiguous_text",
                    f"The text occurs {found} times; include more surrounding text so it "
                    "occurs once, or pass replace_all=true",
                )
            data = text.replace(old, new, -1 if replace_all else 1).encode("utf-8")
            self._size(len(data))
            self._install(parts, path, info, parent_before, data)
        return (found if replace_all else 1), len(data)

    def _is_protected(self, info: os.stat_result) -> bool:
        """Return whether *info* is one of this scope's undeletable files."""
        for protected in self.protected:
            try:
                candidate = self.root.joinpath(*protected).lstat()
            except FileNotFoundError:
                continue
            if os.path.samestat(candidate, info):
                return True
        return False

    def delete(self, parts: tuple[str, ...]) -> str:
        """Remove one regular file; return its relative path."""
        with self.write_lock:
            path, info = self._target(parts, create=False)
            if info is None:
                raise _ScopedFileError("missing_file", "The candidate file does not exist")
            if self._is_protected(info):
                raise _ScopedFileError(
                    "protected_file",
                    f"{'/'.join(parts)} is required here and cannot be deleted; replace "
                    "its content with write_file or replace_in_file",
                )
            path.unlink()
            directory_fsync(path.parent)
        return path.relative_to(self.root).as_posix()

    def inventory(self) -> tuple[list[dict[str, object]], bool]:
        """Return the sorted authored files and whether the listing was cut short.

        Runner-owned metadata and interpreter bytecode are not authored files
        and are left out. A symlink or special file is an error, as it is for
        every other operation in this scope.
        """
        entries: list[dict[str, object]] = []
        with self.write_lock:
            self.check_root()
            for current, directories, names in os.walk(self.root, followlinks=False):
                folder = Path(current)
                directories[:] = sorted(name for name in directories if name != "__pycache__")
                for name in directories:
                    if stat.S_ISLNK((folder / name).lstat().st_mode):
                        raise _ScopedFileError("symlink", f"Directory is a symlink: {name}")
                for name in names:
                    if name.casefold() in _RESERVED_NAMES or name.endswith(_BYTECODE_SUFFIXES):
                        continue
                    info = (folder / name).lstat()
                    if stat.S_ISLNK(info.st_mode):
                        raise _ScopedFileError("symlink", f"File is a symlink: {name}")
                    if not stat.S_ISREG(info.st_mode):
                        raise _ScopedFileError("invalid_path", f"Not a regular file: {name}")
                    entries.append(
                        {
                            "path": (folder / name).relative_to(self.root).as_posix(),
                            "bytes": info.st_size,
                        }
                    )
        entries.sort(key=lambda entry: str(entry["path"]))
        return entries[: self.max_files], len(entries) > self.max_files

    def make_directory(self, parts: tuple[str, ...]) -> str:
        with self.write_lock:
            return self._directory(parts, create=True).relative_to(self.root).as_posix()


def _read_tool(scope: _ScopedFiles) -> Callable[..., object]:
    @tool()
    @tool_read
    async def read_file(path: str) -> dict[str, object]:
        """Read a UTF-8 file by its relative path inside this authoring root."""
        try:
            parts = scope.parts(path)
            await scope.authorize(parts, "read", "read_file")
            content = await asyncio.to_thread(scope.read, parts)
            return {"ok": True, "content": content}
        except (OSError, ValueError) as exc:
            return _error(exc)

    return read_file


def make_scoped_reader_tools(
    root: Path,
    *,
    suffixes: frozenset[str],
    max_file_bytes: int,
    verify_owner: Callable[[], object] | None = None,
) -> list[Callable[..., object]]:
    """Build authoring tools with read access to approved files in one root."""
    return [
        _read_tool(
            _ScopedFiles(
                root,
                suffixes=suffixes,
                max_file_bytes=max_file_bytes,
                max_files=0,
                verify_owner=verify_owner,
            )
        )
    ]


def _writer_tools(scope: _ScopedFiles) -> list[Callable[..., object]]:
    @tool()
    @tool_write
    async def write_file(path: str, content: str) -> dict[str, object]:
        """Atomically write UTF-8 content to a file inside this authoring root."""
        try:
            parts = scope.parts(path)
            await scope.authorize(parts, "write", "write_file")
            written = await asyncio.to_thread(scope.write, parts, content, append=False)
            return {"ok": True, "bytes_written": written}
        except (OSError, ValueError) as exc:
            return _error(exc)

    @tool()
    @tool_write
    async def append_file(path: str, content: str) -> dict[str, object]:
        """Append UTF-8 content to an existing file inside this authoring root."""
        try:
            parts = scope.parts(path)
            await scope.authorize(parts, "write", "append_file")
            written = await asyncio.to_thread(scope.write, parts, content, append=True)
            return {"ok": True, "bytes_written": written}
        except (OSError, ValueError) as exc:
            return _error(exc)

    @tool()
    @tool_write
    async def make_directory(path: str) -> dict[str, object]:
        """Create a relative subdirectory inside this authoring root."""
        try:
            parts = scope.parts(path, directory=True)
            await scope.authorize(parts, "write", "make_directory")
            created = await asyncio.to_thread(scope.make_directory, parts)
            return {"ok": True, "path": created}
        except (OSError, ValueError) as exc:
            return _error(exc)

    return [make_directory, _read_tool(scope), write_file, append_file]


def _revision_tools(scope: _ScopedFiles) -> list[Callable[..., object]]:
    @tool()
    @tool_read
    async def list_files() -> dict[str, object]:
        """List every authored file inside this authoring root with its size in bytes."""
        try:
            await scope.authorize((), "list", "list_files")
            files, truncated = await asyncio.to_thread(scope.inventory)
            return {
                "ok": True,
                "files": files,
                "count": len(files),
                "truncated": truncated,
            }
        except (OSError, ValueError) as exc:
            return _error(exc)

    @tool()
    @tool_write
    async def replace_in_file(
        path: str, old: str, new: str, replace_all: bool = False
    ) -> dict[str, object]:
        """Replace exact text in a file inside this authoring root; it must occur once.

        Nothing is written when the text is missing, or occurs more than once
        without replace_all.

        Args:
            path: Relative path of the file to edit.
            old: The exact text to replace, including whitespace. It must occur exactly once.
            new: The text that takes its place.
            replace_all: Replace every occurrence instead of requiring exactly one.
        """
        try:
            parts = scope.parts(path)
            await scope.authorize(parts, "write", "replace_in_file")
            replaced, size = await asyncio.to_thread(
                scope.replace, parts, old, new, replace_all=replace_all is True
            )
            return {"ok": True, "replacements": replaced, "bytes": size}
        except (OSError, ValueError) as exc:
            return _error(exc)

    @tool()
    @tool_write
    async def delete_file(path: str) -> dict[str, object]:
        """Delete one file inside this authoring root that is no longer needed."""
        try:
            parts = scope.parts(path)
            await scope.authorize(parts, "delete", "delete_file")
            deleted = await asyncio.to_thread(scope.delete, parts)
            return {"ok": True, "path": deleted}
        except (OSError, ValueError) as exc:
            return _error(exc)

    return [list_files, replace_in_file, delete_file]


def make_scoped_writer_tools(
    root: Path,
    *,
    suffixes: frozenset[str],
    max_file_bytes: int,
    max_files: int,
    verify_owner: Callable[[], object] | None = None,
) -> list[Callable[..., object]]:
    """Build bounded read and write tools inside the runner's authoring root."""
    return _writer_tools(
        _ScopedFiles(
            root,
            suffixes=suffixes,
            max_file_bytes=max_file_bytes,
            max_files=max_files,
            verify_owner=verify_owner,
        )
    )


def make_scoped_editor_tools(
    root: Path,
    *,
    suffixes: frozenset[str],
    max_file_bytes: int,
    max_files: int,
    protected: frozenset[str] = frozenset(),
    verify_owner: Callable[[], object] | None = None,
) -> list[Callable[..., object]]:
    """Build the writer tools plus list, replace and delete over one shared root.

    *protected* names relative paths ``delete_file`` refuses, such as a
    package's entry point. Every tool applies the same path, suffix, symlink,
    size and ownership checks, and they serialize on one lock.
    """
    scope = _ScopedFiles(
        root,
        suffixes=suffixes,
        max_file_bytes=max_file_bytes,
        max_files=max_files,
        verify_owner=verify_owner,
        protected=protected,
    )
    return [*_writer_tools(scope), *_revision_tools(scope)]
