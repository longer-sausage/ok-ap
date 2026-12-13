"""花会考核固定试用队。按画面确认出战槽位，避免在切人动画中放错技能。"""

from math import inf

from src.combat.flash_defense import DEFAULT_FLASH_SAMPLE_HZ
from src.combat.flash_response import FlashResponse
from src.combat.team_manager import TeamManager
from src.image.combat_flash import read_trial_flash
from src.image.combat_hud import read_boss_state, shield_prompt_visible, skill_ready
from src.image.element_marks import read_element_marks
from src.image.kibo_hunt import has_kibo_target_lock
from src.image.xiaoyu_fan import read_xiaoyu_fan

XIAOYU, MAPLE, STARBORN = range(3)
ORDER = (XIAOYU, STARBORN, MAPLE)


class FlowerTrial:
    def __init__(self):
        self.current = None
        self.opening = True
        self.started = 0.0
        self.next_switch = 0.0
        self.switch_attempts = 0
        self.last_cast: dict[str, float] = {}
        self.bond_until = 0.0
        self.last_break = -inf
        self.last_lock = -inf
        self.lock_seen = -inf
        self.lock_attempts = 0
        self.flash = FlashResponse(DEFAULT_FLASH_SAMPLE_HZ)

    def step(self, frame, alive: tuple[bool, bool, bool], now: float) -> str | None:
        """仅由考核倒计时和试用队伍均已确认的帧调用。"""
        if not any(alive):
            return None
        if color := self.flash.observe(frame, now, read_trial_flash):
            return "parry" if color == "yellow" else "lshift"
        if shield_prompt_visible(frame) and not read_boss_state(frame).broken:
            if now - self.last_break >= 0.35:
                self.last_break = now
                return "f"
            return None
        # 中键也会解除锁定，短暂被特效遮住时不要切换。未找到目标仍继续打。
        if has_kibo_target_lock(frame, exclude_timer=True):
            self.lock_seen = now
            self.lock_attempts = 0
        elif (
            now - self.lock_seen > 1.5
            and now - self.last_cast.get("r", -inf) > 4
            and now - self.last_lock > (3 if self.lock_attempts < 2 else 10)
        ):
            self.last_lock = now
            self.lock_attempts += 1
            return "middle"
        return self.action(frame, alive, now)

    def action(self, frame, alive: tuple[bool, bool, bool], now: float) -> str | None:
        valid, slot, count = TeamManager.team_state(frame)
        if not valid or count != 3 or not alive[slot]:
            return None
        if self.current != slot:
            if self.current is not None or slot != XIAOYU:
                self.opening = False
            self.current = slot
            self.started = now
            self.switch_attempts = 0
            self.last_cast.clear()
            self.bond_until = 0.0

        elapsed = now - self.started
        solo = sum(alive) == 1
        if solo:
            self.opening = False
        if self.opening:
            # 小玉先打出风印，再由星临者复制。
            if elapsed < 2.8 and (elapsed < 1.4 or not read_element_marks(frame)["wind"]):
                return "attack"
        elif slot == XIAOYU:
            fan = read_xiaoyu_fan(frame)
            bursting = now - self.last_cast.get("r", -inf) < 5
            # R 后扇面刚点亮时可能仍完全打开，自然蓄满则等扇骨开始合拢。
            if fan is not None and (fan.bonded or (bursting and fan.lit)):
                self.bond_until = now + 10 * fan.angle / 60
            if now < self.bond_until:
                return self._xiaoyu_attack(frame, now, bonded=True)
            # 星决技动画持续数秒，扇面亮起前也不要抢先切走。
            if (solo or elapsed < 15) and bursting:
                return "attack"
            if solo or elapsed < 10:
                if skill := self._skill(frame, now, ("r", "q")):
                    return skill
                return self._xiaoyu_attack(frame, now, bonded=False)
        elif elapsed < (5 if slot == MAPLE else 3.5):
            if slot == MAPLE and "heavy" not in self.last_cast:
                self.last_cast["heavy"] = now
                return "heavy"
            if skill := self._skill(frame, now):
                return skill
            # 星临者先用 E 复制印记，空档重击一次触发考核增益，切人前留出长按时间。
            if (
                slot == STARBORN
                and "heavy" not in self.last_cast
                and 1 <= elapsed < 2.8
                and now - self.last_cast.get("e", -inf) >= 0.5
            ):
                self.last_cast["heavy"] = now
                return "heavy"
            return "attack"

        # 读到目标上场才重置计时。切换被打断时限制重试频率，避免卡在数字键循环。
        if now < self.next_switch:
            return None
        if self.switch_attempts >= 3:
            self.switch_attempts = 0
            self.next_switch = now + 1
            return "attack"
        i = ORDER.index(slot)
        for offset in (1, 2):
            target = ORDER[(i + offset) % 3]
            if alive[target]:
                self.next_switch = now + 0.65
                self.switch_attempts += 1
                return str(target + 1)
        return self._skill(frame, now) or "attack"

    def _xiaoyu_attack(self, frame, now, *, bonded: bool) -> str:
        marks = read_element_marks(frame)
        since_heavy = now - self.last_cast.get("heavy", -inf)
        can_heavy = since_heavy >= 1.6 and now - self.last_cast.get("e", -inf) >= 0.45
        # 强化后有风先派生重击，再穿插有光的 E。两次长按间留出普攻连段。
        if bonded and marks["wind"] and can_heavy and self.bond_until - now >= 0.65:
            self.last_cast["heavy"] = now
            return "heavy"
        # 星决技可能耗尽光印，强化后首个 E 仍可打出基础伤害并衔接重击。
        after_burst = bonded and "r" in self.last_cast and self.last_cast.get("e", -inf) < self.last_cast["r"]
        if (marks["light"] or after_burst) and since_heavy >= 0.65 and self._skill(frame, now, ("e",)):
            return "e"
        # 未强化时即使缺风也能靠重击蓄满扇面。
        if not bonded and can_heavy:
            self.last_cast["heavy"] = now
            return "heavy"
        return "attack"

    def _skill(self, frame, now, keys=("r", "q", "e")):
        for key in keys:
            if now - self.last_cast.get(key, -inf) > 1.1 and skill_ready(frame, key):
                self.last_cast[key] = now
                return key
        return None
