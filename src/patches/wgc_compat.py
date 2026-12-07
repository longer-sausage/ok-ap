"""Permit a normal, bordered WGC probe on supported pre-20348 Windows builds."""

from functools import wraps
from typing import Any

import ok
from ok.device.capture_methods import update
from ok.util import window
from ok.util.logger import Logger

logger = Logger.get_logger(__name__)


def _has_window_capture_factory() -> bool:
    from ok.rotypes.roapi import GetActivationFactory
    from ok.rotypes.Windows.Graphics.Capture import IGraphicsCaptureItemInterop

    return bool(GetActivationFactory('Windows.Graphics.Capture.GraphicsCaptureItem').astype(
        IGraphicsCaptureItemInterop))


def install_wgc_compat() -> None:
    original = window.windows_graphics_available
    if getattr(original, '_ok_ap_bordered_wgc', False):
        return

    @wraps(original)
    def available() -> bool:
        if not window.WGC_MIN_BUILD <= window.WINDOWS_BUILD_NUMBER < window.WGC_NO_BORDER_MIN_BUILD:
            return original()
        try:
            return _has_window_capture_factory()
        except Exception as error:
            logger.warning(f'Bordered WGC unavailable: {error}')
            return False

    # 猴子补丁会替换模块级名字；ty 无法推断动态属性与包装签名，这里显式放宽。
    patched: Any = available
    patched._ok_ap_bordered_wgc = True
    window.windows_graphics_available = patched
    update.windows_graphics_available = patched
    # OK resolves this name lazily, but another importer may have cached it.
    ok.windows_graphics_available = patched
