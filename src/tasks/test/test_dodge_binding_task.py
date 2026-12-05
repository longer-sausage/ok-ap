from time import monotonic

from ok.util.process import is_admin

from src.core.base_game_task import BaseGameTask
from src.core.game_window import ManualCaptureError, capture_manual_frame
from src.icons import Icons
from src.interaction.game_bindings import LABEL, MOUSE, binding, tap_dodge
from src.route.navigation import party_and_minimap_visible


class TestDodgeBindingTask(BaseGameTask):
    """Exercise the same single dodge input used in combat while standing in the world."""

    needs_frame = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = self.tr("单次闪避测试")
        self.description = self.tr("在大世界按一次已配置的闪避键，保存动作前后的画面。")
        self.icon = Icons.Test
        self.visible = self.debug

    def run(self):
        device = self.executor.device_manager
        before = capture_manual_frame(device)
        hwnd = device.hwnd_window.hwnd
        if not (self._map_hud(before) or party_and_minimap_visible(before)):
            raise ManualCaptureError(self.tr("当前画面未识别到大世界 HUD，测试已停止。"))
        self.screenshot("dodge_before", frame=before)
        if not self.can_input_in_foreground(hwnd):
            raise ManualCaptureError(self.tr("游戏窗口已失去焦点。"))
        physical = binding("lshift")
        method = "foreground window mouse messages" if physical in MOUSE else "keyboard"
        self.log_info(f"Dodge input: {LABEL[physical]}, method={method}, hwnd={hwnd}, backend={type(self.executor.interaction).__name__}, "
                      f"admin={is_admin()}, task={__file__}")
        started = monotonic()
        if tap_dodge(self) is False:
            raise RuntimeError(self.tr("闪避输入未发送。"))
        for _ in range(6):
            if not self.can_input_in_foreground(hwnd):
                break
            frame = capture_manual_frame(device)
            elapsed_ms = round((monotonic() - started) * 1000)
            self.screenshot(f"dodge_after_{elapsed_ms:04d}ms", frame=frame)
            self.sleep(0.08)
