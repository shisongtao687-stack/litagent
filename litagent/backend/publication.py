from __future__ import annotations

import ctypes
import errno
import json
import logging
import os
import shutil
import stat
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from .errors import BadRequestError

if os.name == "nt":
    import msvcrt
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", _FILETIME),
            ("ftLastAccessTime", _FILETIME),
            ("ftLastWriteTime", _FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    _CreateFileW = _kernel32.CreateFileW
    _CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _CreateFileW.restype = wintypes.HANDLE

    _GetFileInformationByHandle = _kernel32.GetFileInformationByHandle
    _GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION)]
    _GetFileInformationByHandle.restype = wintypes.BOOL

    _GetFileType = _kernel32.GetFileType
    _GetFileType.argtypes = [wintypes.HANDLE]
    _GetFileType.restype = wintypes.DWORD

    _CloseHandle = _kernel32.CloseHandle
    _CloseHandle.argtypes = [wintypes.HANDLE]
    _CloseHandle.restype = wintypes.BOOL

    _GENERIC_READ = 0x80000000
    _FILE_SHARE_ALL = 0x00000001 | 0x00000002 | 0x00000004
    _OPEN_EXISTING = 3
    _FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    _FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    _FILE_ATTRIBUTE_DIRECTORY = 0x00000010
    _FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
    _FILE_TYPE_DISK = 1
    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
else:
    import fcntl

_LOCKS_GUARD = threading.Lock()
_IN_PROCESS_LOCKS: dict[Path, threading.RLock] = {}

_ACTIVE_COND = threading.Condition()
_ACTIVE_WRITES: dict[Path, int] = {}


def contained(root: Path, path: str | Path) -> Path:
    resolved = Path(path).resolve()
    if not resolved.is_relative_to(root) or resolved == root:
        raise BadRequestError("Invalid library path")
    return resolved


def contained_target(root: Path, path: str | Path) -> Path:
    """Resolve parent containment without following a symlink/reparse point on the leaf."""
    resolved_root = Path(root).resolve()
    raw = Path(path)
    resolved_parent = raw.parent.resolve()
    if not (resolved_parent == resolved_root or resolved_parent.is_relative_to(resolved_root)):
        raise BadRequestError("Invalid library path")
    if not raw.name or raw.name in (".", ".."):
        raise BadRequestError("Invalid library path")
    return resolved_parent / raw.name


def open_regular_nofollow(path: Path, *, error_message: str = "Invalid library path"):
    """Open `path` for binary reading without following symlinks or Windows reparse points.

    Returns an open binary file object verified on the same handle/fd, or `None` if the
    file does not exist. Raises `BadRequestError` for symlinks, junctions, directories,
    or non-regular files.
    """
    if os.name == "nt":
        handle = _CreateFileW(
            str(path),
            _GENERIC_READ,
            _FILE_SHARE_ALL,
            None,
            _OPEN_EXISTING,
            _FILE_FLAG_OPEN_REPARSE_POINT | _FILE_FLAG_BACKUP_SEMANTICS,
            None,
        )
        if handle == _INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            if err in (2, 3):  # ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND
                return None
            raise OSError(0, f"Unable to open file (winerr={err})", str(path), err)
        info = _BY_HANDLE_FILE_INFORMATION()
        ok = _GetFileInformationByHandle(handle, ctypes.byref(info))
        file_type = _GetFileType(handle) if ok else 0
        if (
            not ok
            or (info.dwFileAttributes & (_FILE_ATTRIBUTE_REPARSE_POINT | _FILE_ATTRIBUTE_DIRECTORY))
            or file_type != _FILE_TYPE_DISK
        ):
            _CloseHandle(handle)
            raise BadRequestError(error_message)
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
        except Exception:
            _CloseHandle(handle)
            raise
        return os.fdopen(fd, "rb")

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.EISDIR):
            raise BadRequestError(error_message) from None
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            raise BadRequestError(error_message)
        return os.fdopen(fd, "rb")
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def _get_in_process_lock(root: Path) -> threading.RLock:
    with _LOCKS_GUARD:
        lock = _IN_PROCESS_LOCKS.get(root)
        if lock is None:
            lock = threading.RLock()
            _IN_PROCESS_LOCKS[root] = lock
        return lock


@contextmanager
def _cross_process_lock(root: Path, timeout: float = 30.0):
    """Acquire an exclusive lock across threads and processes for `root`."""
    mem_lock = _get_in_process_lock(root)
    lock_path = root / ".litagent.lock"
    with mem_lock:
        root.mkdir(parents=True, exist_ok=True)
        fh = open(lock_path, "a+b")
        try:
            fh.seek(0)
            if os.fstat(fh.fileno()).st_size == 0:
                fh.write(b"0")
                fh.flush()
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fh.seek(0)
                    if os.name == "nt":
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for library lock: {lock_path}")
                    time.sleep(0.01)
            try:
                yield
            finally:
                try:
                    fh.seek(0)
                    if os.name == "nt":
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            fh.close()


def wait_for_publications(root: Path | None = None, timeout: float = 10.0) -> bool:
    """Wait until active in-flight publications complete (for clean shutdown)."""
    target = Path(root).resolve() if root is not None else None
    deadline = time.monotonic() + max(0.0, timeout)
    with _ACTIVE_COND:
        while True:
            if target is not None:
                pending = _ACTIVE_WRITES.get(target, 0)
            else:
                pending = sum(_ACTIVE_WRITES.values())
            if pending <= 0:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            _ACTIVE_COND.wait(timeout=remaining)


class Publication:
    def __init__(self, store):
        self.store = store
        self._staged: list[Path] = []
        # Each entry: (target_path, backup_path_or_None)
        self._ops: list[tuple[Path, Path | None]] = []

    def _temporary(self, target: Path, prefix: str = ".litagent_tmp_") -> Path:
        handle = NamedTemporaryFile(dir=target.parent, prefix=prefix, delete=False)
        handle.close()
        return Path(handle.name)

    def publish(self, target: str | Path, *, content: str | None = None, source: str | Path | None = None) -> None:
        target_path = contained_target(self.store.root, target)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        staged = self._temporary(target_path, prefix=".litagent_stage_")
        self._staged.append(staged)
        if source is None:
            staged.write_bytes((content or "").encode("utf-8"))
        else:
            shutil.copyfile(source, staged)

        backup: Path | None = None
        existing_fh = open_regular_nofollow(target_path)
        if existing_fh is not None:
            with existing_fh:
                backup = self._temporary(target_path, prefix=".litagent_bak_")
                with backup.open("wb") as backup_fh:
                    shutil.copyfileobj(existing_fh, backup_fh)

        os.replace(staged, target_path)
        self._ops.append((target_path, backup))

    def text(self, target: str | Path, content: str) -> None:
        self.publish(target, content=content)

    def cleanup_on_success(self) -> None:
        for staged in self._staged:
            staged.unlink(missing_ok=True)
        for _, backup in self._ops:
            if backup is not None:
                backup.unlink(missing_ok=True)
        self._staged.clear()
        self._ops.clear()

    def restore_on_failure(self) -> None:
        """Restore published files in reverse order; preserve backups & log if any restore fails."""
        for staged in self._staged:
            staged.unlink(missing_ok=True)
        self._staged.clear()

        failed_records: list[dict[str, str]] = []
        restore_error: Exception | None = None
        for target, backup in reversed(self._ops):
            try:
                if backup is not None:
                    os.replace(backup, target)
                else:
                    target.unlink(missing_ok=True)
            except Exception as exc:
                restore_error = exc
                logging.exception("Failed to restore %s from backup %s", target, backup)
                failed_records.append(
                    {
                        "target": str(target),
                        "backup": str(backup) if backup is not None else "",
                        "error": str(exc),
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                )
        self._ops.clear()

        if failed_records:
            recovery_log = self.store.root / ".litagent_recovery.json"
            try:
                existing = json.loads(recovery_log.read_text(encoding="utf-8")) if recovery_log.is_file() else []
                if not isinstance(existing, list):
                    existing = []
            except Exception:
                existing = []
            existing.extend(failed_records)
            try:
                recovery_log.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                logging.exception("Failed to persist recovery journal")
            if restore_error is not None:
                raise restore_error


@contextmanager
def publication(store):
    root = store.root.resolve()
    with _ACTIVE_COND:
        _ACTIVE_WRITES[root] = _ACTIVE_WRITES.get(root, 0) + 1
    try:
        # Hold the exclusive library lock across BOTH SQLite commit/rollback AND file restoration.
        with _cross_process_lock(root):
            files = Publication(store)
            try:
                with store.transaction():
                    yield files
            except BaseException:
                files.restore_on_failure()
                raise
            else:
                files.cleanup_on_success()
    finally:
        with _ACTIVE_COND:
            remaining = _ACTIVE_WRITES.get(root, 1) - 1
            if remaining <= 0:
                _ACTIVE_WRITES.pop(root, None)
            else:
                _ACTIVE_WRITES[root] = remaining
            _ACTIVE_COND.notify_all()
