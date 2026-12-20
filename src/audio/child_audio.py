"""Relay child-session game PCM over the existing authenticated agent connection."""

from __future__ import annotations

from collections import deque
from threading import Event, Lock, Thread
from time import perf_counter

import win32process

from src.audio.matching import AudioPacket
from src.audio.wasapi import capture_process

_LEASE = 1.0
_MAX_PACKETS = 32  # Normally 320 ms; the sender drops old packets on a stalled host.


class _CaptureLease:
    def __init__(self, token: str, hwnd: int, pid: int):
        self.token = token
        self.hwnd = hwnd
        self.pid = pid
        self.deadline = perf_counter() + _LEASE
        self.stop = Event()
        self.error: str | None = None
        self._lock = Lock()
        self._packets: deque[AudioPacket] = deque(maxlen=_MAX_PACKETS)
        self._dropped = False
        self.worker = Thread(target=self._run, name="ChildSessionAudio", daemon=True)

    def _run(self) -> None:
        try:
            capture_process(self.pid, self.expired, self._push)
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__
        finally:
            self.stop.set()

    def expired(self) -> bool:
        return self.stop.is_set() or perf_counter() >= self.deadline

    def _push(self, packet: AudioPacket) -> None:
        with self._lock:
            self._dropped |= len(self._packets) == _MAX_PACKETS
            self._packets.append(packet)

    def drain(self):
        with self._lock:
            packets = list(self._packets)
            dropped = self._dropped
            self._packets.clear()
            self._dropped = False
        headers = [
            (len(packet.pcm), packet.started_at, packet.discontinuity or (dropped and i == 0))
            for i, packet in enumerate(packets)
        ]
        return {"packets": headers}, b"".join(packet.pcm for packet in packets)


class ChildAudioRelay:
    def __init__(self, window, session_id: int):
        self._window = window
        self._session_id = session_id
        self._lease: _CaptureLease | None = None

    def read(self, token):
        """Called serially by the agent; the capture thread owns the WASAPI client."""
        from ok.child_session.win_api import process_session_id

        if not isinstance(token, str) or len(token) != 32:
            return {"error": "Invalid audio listener"}, None
        hwnd = self._window.hwnd
        if not hwnd:
            self.close()
            return {"error": "Game window not found in the child session"}, None
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        lease = self._lease
        if lease is None or lease.token != token:
            if lease is not None and not lease.expired():
                return {"error": "Child-session audio already has an active listener"}, None
            if process_session_id(pid) != self._session_id:
                return {"error": "Game window is outside the child session"}, None
            lease = self._lease = _CaptureLease(token, hwnd, pid)
            lease.worker.start()
        elif (lease.hwnd, lease.pid) != (hwnd, pid):
            self.close()
            return {"error": "Child-session game window changed"}, None
        if lease.expired():
            return {"error": lease.error or "Child-session audio capture stopped"}, None
        lease.deadline = perf_counter() + _LEASE
        return lease.drain()

    def close(self, token=None) -> None:
        lease = self._lease
        if lease is not None and (token is None or token == lease.token):
            lease.stop.set()
            self._lease = None
