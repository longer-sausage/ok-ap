from src.char.base_char import BaseChar, SwitchPriority
from src.image.combat_hud import skill_ready


class Morwyn(BaseChar):
    display_name = "末音"
    defer_opening = True

    ATTACK_DOWN_TIME = 0.045
    ATTACK_INTERVAL = 0.28
    POST_SKILL_DELAY = 0.35
    POST_BURST_DELAY = 0.45

    def get_switch_priority(self, current_char: BaseChar | None = None) -> int:
        """队友各完成一次行动后轮到末音，下一轮从她这次行动结束重新计起。"""
        last_turn = self.last_perform_end
        if any(ally.last_perform_end <= last_turn for ally in self.combat.chars if ally is not self):
            return SwitchPriority.LOW
        return SwitchPriority.HIGH

    def do_perform(self) -> None:
        # 入场触发星携技的同时施放奇波技 Q
        self.cast_skill("q")
        if self._is_skill_ready("r"):
            self._perform_burst_rotation()
        else:
            self._perform_sustain_rotation()

    def _perform_burst_rotation(self) -> None:
        """有大招爆发轴：Q -> A*3 -> E -> A*3 -> R(重置1层E) -> E -> A*3。"""
        if not self._attack_combo(3):
            return
        if self._cast_e_once():
            if not self._attack_combo(3):
                return
        if self.cast_skill("r"):
            if not self._wait(self.POST_BURST_DELAY):
                return
            if self._cast_e_once():
                self._attack_combo(3)

    def _perform_sustain_rotation(self) -> None:
        """无大招续航轴：Q -> A*2 -> (E -> A*2)*2 -> A*5。"""
        if not self._attack_combo(2):
            return
        for _ in range(2):
            if self._cast_e_once():
                if not self._attack_combo(2):
                    return
        self._attack_combo(5)

    def _is_skill_ready(self, key: str) -> bool:
        for frame in self.action_frames(1.0):
            return skill_ready(frame, key)
        return False

    def _cast_e_once(self) -> bool:
        """单次施放星鸣技 E。末音 E 为 2 层充能，避免 cast_skill 连按把两层一次性打空。"""
        pressed = False
        resume_at = 0.0
        for frame in self.action_frames(self.POST_SKILL_DELAY + 1.0):
            now = self.task.active_time()
            if not pressed:
                if not skill_ready(frame, "e"):
                    return False
                self.task.send_key("e")
                pressed = True
                resume_at = self.task.active_time() + self.POST_SKILL_DELAY
                continue
            if now >= resume_at:
                return True
        return False

    def _attack_combo(self, count: int) -> bool:
        """按固定间隔执行 count 段普攻，保留末段命中窗口并响应脱战/手动切人。"""
        hits = 0
        next_attack = self.task.active_time()
        for _ in self.action_frames(count * self.ATTACK_INTERVAL + 2.0):
            now = self.task.active_time()
            if hits >= count:
                if now >= next_attack:
                    return True
                continue
            if now >= next_attack:
                self.task.click(down_time=self.ATTACK_DOWN_TIME)
                hits += 1
                next_attack = self.task.active_time() + self.ATTACK_INTERVAL
        return False

    def _wait(self, duration: float) -> bool:
        until = self.task.active_time() + duration
        for _ in self.action_frames(duration + 1.0):
            if self.task.active_time() >= until:
                return True
        return False
