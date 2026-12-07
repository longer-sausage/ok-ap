"""任务通用能力库的组合入口。

各能力按职责拆在同目录的独立 mixin 里；本模块只把它们组合成一个 ``RuntimeMixin``，
让 ``BaseGameTask`` 的继承链保持不变。任务代码照旧直接调用 ``self.find_button`` /
``self.wait_action_result`` 等方法，不需要知道它来自哪个 mixin。
"""

from __future__ import annotations

from src.core.base_mixin.action_mixin import ActionMixin
from src.core.base_mixin.button_mixin import ButtonMixin
from src.core.base_mixin.input_mixin import InputMixin
from src.core.base_mixin.resolution_mixin import ResolutionMixin
from src.core.base_mixin.window_mixin import WindowMixin
from src.core.base_mixin.yolo_mixin import YoloMixin


class RuntimeMixin(
    WindowMixin,
    ResolutionMixin,
    YoloMixin,
    ButtonMixin,
    InputMixin,
    ActionMixin,
):
    """视觉识别、按键输入、鼠标控制与模型加载能力（纯工具方法）。"""
