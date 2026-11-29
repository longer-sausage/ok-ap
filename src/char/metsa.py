from src.char.base_char import BaseChar


class Metsa(BaseChar):
    display_name = "米砂"
    HEAVY_DOWN_TIME = 0.65
    HEAVY_SETTLE_TIME = 0.35

    def do_perform(self) -> None:
        # 顺序与 BaseChar.cast_rotation() 一致：R(回血+风印记) -> E(聚怪+减防) -> Q(奇波技)
        self.cast_rotation()
        self._heavy_attack()

    def _heavy_attack(self) -> None:
        """技能后补一次重击，聚拢掉落物种子并触发「新生」全队攻击增益。"""
        clicked = False
        settle_until = 0.0
        for _ in self.action_frames(self.HEAVY_DOWN_TIME + self.HEAVY_SETTLE_TIME + 1.0):
            now = self.task.active_time()
            if not clicked:
                self.task.click(down_time=self.HEAVY_DOWN_TIME)
                clicked = True
                settle_until = self.task.active_time() + self.HEAVY_SETTLE_TIME
                continue
            if now >= settle_until:
                return
