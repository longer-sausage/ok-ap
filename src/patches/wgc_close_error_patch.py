"""仅在退出时降级 WGC 跨线程关闭错误，保留运行期的捕获重建异常。"""

from __future__ import annotations

import re
from collections.abc import Callable
from functools import wraps
from typing import Protocol, cast

from ok import Logger

logger = Logger.get_logger(__name__)
_PATCH_INSTALLED = False
_RPC_E_WRONG_THREAD = 0x8001010E


class _WgcMethod(Protocol):
    close: Callable[..., object]


def _wrong_thread(error: Exception) -> bool:
    for name in ("hresult", "winerror"):
        code = getattr(error, name, None)
        if isinstance(code, int):
            return code & 0xFFFFFFFF == _RPC_E_WRONG_THREAD
    # ok.rotypes 也可能只在异常消息中保留 HRESULT。
    return re.search(r"\bHRESULT\s+0x8001010E\b", str(error), re.IGNORECASE) is not None


def install_wgc_close_error_patch() -> None:
    global _PATCH_INSTALLED
    if _PATCH_INSTALLED:
        return

    from ok.device.capture_methods.windows_graphics import WindowsGraphicsCaptureMethod

    original_close = WindowsGraphicsCaptureMethod.close

    @wraps(original_close)
    def close(self):
        try:
            return original_close(self)
        except Exception as error:
            event = getattr(self, "exit_event", None)
            if event is None or not event.is_set() or not _wrong_thread(error):
                raise
            logger.warning(f"退出时跨线程关闭 WGC 失败：{error}")

    cast(_WgcMethod, WindowsGraphicsCaptureMethod).close = close
    _PATCH_INSTALLED = True
