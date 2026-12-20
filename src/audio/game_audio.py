"""Bind the audio listener to the current Windows game connection."""

from __future__ import annotations

from contextlib import suppress
from time import sleep
from uuid import uuid4

import pywintypes
import win32process
from ok.child_session.client import AgentClient
from ok.child_session.protocol import AgentError

from src.audio.listener import AudioListener
from src.audio.matching import AudioPacket, AudioTemplate
from src.audio.wasapi import capture_process
from src.interaction.child_session import is_child_session_window
from src.interaction.cloud_game import CloudCapture


def _child_source(project_dir, stopped, push) -> None:
    # Keep audio RPCs off the connection used for frames and input.
    client = AgentClient(project_dir)
    token = uuid4().hex
    connected = False
    try:
        while not stopped():
            reply, payload = client.request("audio_read", listener=token)
            connected = True
            offset = 0
            for size, started_at, discontinuity in reply["packets"]:
                end = offset + size
                if size <= 0 or size % 2 or end > len(payload):
                    raise ValueError("Invalid child-session audio packet")
                push(AudioPacket(payload[offset:end], started_at, discontinuity))
                offset = end
            if offset != len(payload):
                raise ValueError("Invalid child-session audio payload length")
            # The agent bounds this buffer and expires the capture if polling stops.
            sleep(0.02)
    finally:
        if connected:
            with suppress(AgentError, OSError):
                client.call("audio_stop", listener=token)
        client.close()


def _window_pid(hwnd: int) -> int:
    if hwnd:
        with suppress(OSError, pywintypes.error):
            return win32process.GetWindowThreadProcessId(hwnd)[1]
    return 0


def game_audio_listener(device, templates: tuple[AudioTemplate, ...]) -> AudioListener:
    """Capture only the connected game, locally or at its child-session agent."""
    capture = device.capture_method
    window = getattr(capture, "hwnd_window", None)
    child = is_child_session_window(window)
    client = device.child_session_client() if child else None
    hwnd = 0 if child else getattr(window, "hwnd", 0)
    pid = _window_pid(hwnd) if capture is not None and not isinstance(capture, CloudCapture) else 0

    def valid():
        return (
            device.capture_method is capture
            and getattr(capture, "hwnd_window", None) is window
            and (not pid or (getattr(window, "hwnd", 0) == hwnd and _window_pid(hwnd) == pid))
        )

    def source(stopped, push):
        if client is not None:
            _child_source(client.project_dir, stopped, push)
        elif pid:
            capture_process(pid, stopped, push)
        else:
            raise OSError("Audio capture requires a connected local or child-session Windows game")

    return AudioListener(templates, source, valid=valid)
