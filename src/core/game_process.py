"""Process checks shared by the desktop and the agent in its own Windows session."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from enum import Enum, auto

import psutil
import pywintypes
import win32api
import win32event
import win32ts
import winerror
from ok import Logger
from ok.child_session import win_api

logger = Logger.get_logger(__name__)

PROCESS_START_GRACE = 10.0


class LaunchState(Enum):
    RUNNING = auto()
    STARTED = auto()
    PENDING = auto()
    FAILED = auto()


def game_running(session: int, names: Iterable[str], path: str | None) -> bool:
    """A client may be starting without a window or may hide its full path from us."""
    targets = {os.path.basename(name).casefold() for name in names if name}
    if path:
        targets.add(os.path.basename(path).casefold())
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            if (proc.info["name"] or "").casefold() in targets and win_api.process_session_id(
                proc.info["pid"]
            ) == session:
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue
    return False


class SessionConflict(RuntimeError):
    """Another session owns the client or its identity could not be verified."""


def _other_clients(target: int, names: set[str]):
    for proc in psutil.process_iter(["pid", "name"]):
        if (proc.info["name"] or "").casefold() not in names:
            continue
        session = win_api.process_session_id(proc.info["pid"])
        if session is None and not proc.is_running():
            continue
        if session != target:
            yield proc, session


def _close_desktop_client(proc: psutil.Process, desktop: int, path: str) -> None:
    try:
        if (
            not os.path.isabs(path)
            or not os.path.isfile(path)
            or os.path.normcase(proc.exe()) != os.path.normcase(path)
            or proc.username().casefold() != psutil.Process().username().casefold()
            or win_api.process_session_id(proc.pid) != desktop
            or win32ts.WTSGetActiveConsoleSessionId() != desktop
        ):
            raise SessionConflict(f"desktop game identity not confirmed for PID {proc.pid}")
        logger.info(f"unattended child launch: closing desktop game PID {proc.pid} in session {desktop}")
        proc.kill()
        proc.wait(timeout=5)
    except psutil.NoSuchProcess:
        return
    except (psutil.Error, OSError) as exc:
        raise SessionConflict(f"could not close desktop game PID {proc.pid}: {exc}") from exc


@contextmanager
def session_launch(target: int, names: Iterable[str], path: str, *, takeover: bool, via_agent: bool = False):
    """Hold the cross-session gate through the last process check and launch dispatch."""
    allowed = {name.casefold() for name in names}
    try:
        handle = win32event.CreateMutex(pywintypes.SECURITY_ATTRIBUTES(), False, r"Global\OK-AP.GameLaunch")
    except pywintypes.error as exc:
        raise SessionConflict(f"cannot acquire game launch mutex: {exc}") from exc
    try:
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
            raise SessionConflict("another game launch is in progress")
        clients = list(_other_clients(target, allowed))
        if clients:
            desktop = win32ts.WTSGetActiveConsoleSessionId()
            if (
                not takeover
                or len(clients) != 1
                or desktop in (0, -1, 0xFFFFFFFF, target)
                or clients[0][1] != desktop
                or os.path.basename(path).casefold() not in allowed
                or target in (0, -1, 0xFFFFFFFF)
                or target != (win_api.child_session_id() if via_agent else win_api.current_session_id())
                or game_running(target, allowed, path)
            ):
                raise SessionConflict(f"game already running outside target session {target}")
            _close_desktop_client(clients[0][0], desktop, path)
            if any(_other_clients(target, allowed)):
                raise SessionConflict("game still running in another session after desktop shutdown")
        yield
    finally:
        handle.Close()


class SessionGame:
    """Serialize check + dispatch, including retries after a lost agent response."""

    def __init__(self, session: int):
        self.session = session
        self._lock = threading.Lock()
        self._pending_until = 0.0

    def ensure_started(self, names: Iterable[str], path: str | None, launch: Callable[[], bool]) -> LaunchState:
        with self._lock:
            if time.monotonic() < self._pending_until:
                return LaunchState.PENDING
            if game_running(self.session, names, path):
                return LaunchState.RUNNING
            if not launch():
                return LaunchState.FAILED
            # ShellExecute can return before the process is visible to psutil.
            self._pending_until = time.monotonic() + PROCESS_START_GRACE
            return LaunchState.STARTED

    def close(self, stop: Callable):
        with self._lock:
            result = stop()
            self._pending_until = 0.0
            return result
