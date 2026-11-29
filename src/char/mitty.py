from src.char.base_char import BaseChar, SwitchPriority


class Mitty(BaseChar):
    display_name = "米蒂"
    # 蓄力至 3 段才会产生雷印记，按实机攻速可微调此按住时长（单位：秒）
    HOLD_ATTACK_TIME = 1.4
    HOLD_SETTLE_TIME = 0.25

    def get_switch_priority(self, current_char: BaseChar | None = None) -> int:
        """让其他先手辅助（如米砂）先行动，米蒂再上场蓄力叠雷印记并把离场技留给主 C。"""
        if any(
            ally is not self and not ally.defer_opening and ally.last_perform_end <= self.last_perform_end
            for ally in self.combat.chars
        ):
            return SwitchPriority.LOW
        return SwitchPriority.NORMAL

    def do_perform(self) -> None:
        # 先 E/Q + 按住普攻蓄力 3 段叠加雷印记，再开 R 给全队超限会心，最后切人触发离场技
        self.cast_skill("e")
        self.cast_skill("q")
        self._hold_attack()
        self.cast_skill("r")

    def _hold_attack(self) -> None:
        """按住普攻蓄力 3 段触发重击，为「夜栖鸮语」叠层并补充雷印记。"""
        clicked = False
        settle_until = 0.0
        for _ in self.action_frames(self.HOLD_ATTACK_TIME + self.HOLD_SETTLE_TIME + 1.0):
            now = self.task.active_time()
            if not clicked:
                self.task.click(down_time=self.HOLD_ATTACK_TIME)
                clicked = True
                settle_until = self.task.active_time() + self.HOLD_SETTLE_TIME
                continue
            if now >= settle_until:
                return
