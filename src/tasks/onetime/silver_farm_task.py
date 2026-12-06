"""èªå¨å¥æ³¢ç»çº§ï¼æ¥æ¸¡å°å½± Â· å¡æµåå½± åå¤éææ¬é´ï¼åäººæ¾å¥æ³¢æå·æè½æ¬¡æ°ã

æè·¯æ¥èªç¤¾åºè§é¢ï¼æ·±æ¸å¼å±å°±è½æ¾å¥æ³¢æï¼ä¸ãéæ°æææ¬é´ãå ä¹æ ææ¬ï¼
å æ­¤æ¯è½®å¥åº â æ¾å®ä¸ä¸ªå¥æ³¢æ â éæï¼ä¸è½®çº¦åç§ï¼15 è½®åå¥½æå¥æ³¢åä¸¤çº§ï¼
åå»å¿çµå¾é´é¢ç­çº§å¥å±æ¢é¶å¸ã
"""

from __future__ import annotations

from ok import find_boxes_by_name

from src.core.base_game_task import BaseGameTask
from src.data import silver_farm as cfg
from src.data.feature_list import FeatureList
from src.data.page import page_commission
from src.icons import Icons


class AutoSilverFarmTask(BaseGameTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "èªå¨å¥æ³¢ç»çº§"
        self.description = self.tr(
            "å¨æ¥æ¸¡å°å½±Â·å¡æµåå½±åå¤éæ°æææ¬é´ï¼åäººæ¾å¥æ³¢æå·éæ¾æ¬¡æ°ï¼èªå¨æåå¥æ³¢ç­çº§ã"
        )
        self.icon = Icons.Task
        self.default_config = {
            "ä½¿ç¨å°é": "1",
            "éå¤æ¬¡æ°": 15,
            "åè¿æ¶é¿(ç§)": 3.0,
        }
        self.config_description = {
            "ä½¿ç¨å°é": "é¢è®¾ç¼ééçç¬¬å éï¼1~4ï¼ã5 éä»¥ååè¡¨è¦æ»å¨ï¼æä¸æ¯æã",
            "éå¤æ¬¡æ°": "ä¸å±å·å¤å°è½®ï¼ç¤¾åºåæ³æ¯ 15 è½®ã",
            "åè¿æ¶é¿(ç§)": "å¥åºåæä½ W èµ°ååæ±çæ¶é¿ï¼è§è·ç¦»å¾®è°ã",
        }
        self.config_type = {
            "ä½¿ç¨å°é": {"type": "drop_down", "options": [str(i) for i in range(1, cfg.TEAM_VISIBLE_ROWS + 1)]},
        }

    # ââ åºç¡å¨ä½ ââ

    def _click_template(self, feature, time_out=10.0):
        """ç­æ¨¡æ¿åºç°åç¹å»ï¼è¿åæ¯å¦ç¹å°ã"""
        for frame in self.loop(time_out, raise_if_time_out=False):
            if box := self.find_one(feature, frame=frame):
                self.click(box)
                self.sleep(0.4)
                return True
        self.log_warning(f"æ²¡æ¾å°çé¢åç´ ï¼{feature}")
        return False

    def _wait_template(self, feature, time_out=30.0):
        return self.wait_until(lambda: self.find_one(feature) is not None, time_out=time_out, raise_if_not_found=False)

    def _buff_visible(self, frame) -> bool:
        boxes = self.ocr(box=self.box_of_screen(*cfg.BUFF_BOX), frame=frame)
        return bool(find_boxes_by_name(boxes, [cfg.BUFF_MARK]))

    def _enemy_present(self, frame) -> bool:
        boxes = self.ocr(box=self.box_of_screen(*cfg.OBJECTIVE_BOX), frame=frame)
        return bool(find_boxes_by_name(boxes, [cfg.ENEMY_MARK]))

    def _drag_levels(self):
        """æå³å¡åè¡¨å¾å³æ¨ï¼è®©å¡æµåå½± I åå°æå·¦ã"""
        from src.interaction.mouse import smooth_drag

        start, end = cfg.LEVEL_DRAG
        smooth_drag(self.get_game_hwnd(), start, end, 0.35)
        self.sleep(0.4)

    # ââ å¯¼èª ââ

    def _enter_stage(self):
        """ä¸»çé¢ â å¡æµåå½± I å³å¡è¯¦æé¡µã"""
        self.send_key("f4")
        self.log_info("è¿å¥å§æçé¢")
        self.wait_until(lambda: self.ui_page_appear(page_commission), time_out=20, raise_if_not_found=True)

        self.log_info("åå°æåéä¼")
        if not self._click_template(FeatureList.silver_tab_society):
            self.log_warning("æ²¡ç¹å°æåéä¼ï¼åç¹ä¸æ¬¡å°åºå§æåéè¯")
            self.sleep(1.0)
            self._click_template(FeatureList.silver_tab_society)

        self.log_info("æå¼æ¥æ¸¡å°å½±")
        if not self._click_template(FeatureList.silver_card_abyss):
            # å¡çå¨å³ä¾§åºå®ä½ç½®ï¼æ¨¡æ¿å¹éå¤±è´¥æ¶éååæ 
            self.click(1650, 700)
        self.sleep(cfg.ENTER_ANIM)
        self.send_key("esc")
        self._wait_template(FeatureList.silver_shop)

        self.log_info("éæ©å¡æµåå½±")
        self.click(*cfg.CARD_SULIU)
        self.sleep(cfg.ENTER_ANIM)

        self.log_info("æå¨å³å¡åè¡¨å°æå·¦")
        for _ in range(cfg.LEVEL_DRAG_TIMES):
            self._drag_levels()
        self.click(*cfg.LEVEL_1)
        self.sleep(1.0)

    def _start_round(self):
        """å³å¡è¯¦æé¡µï¼é¢è®¾ç¼é â éé â å¼å§ææã"""
        if not self._click_template(FeatureList.silver_team_btn):
            self.log_warning("æ²¡æ¾å°é¢è®¾ç¼éæé®ï¼ç´æ¥å¼å§ææ")
        else:
            self.sleep(1.0)
            team = int(self.config.get("ä½¿ç¨å°é", 1))
            row_y = cfg.TEAM_ROW_FIRST_Y + (team - 1) * cfg.TEAM_ROW_PITCH
            self.log_info(f"éæ©ç¬¬ {team} å°é")
            self.click(cfg.TEAM_ROW_X, row_y)
            self.sleep(0.6)
        self._click_template(FeatureList.silver_start_btn)
        self.sleep(1.0)

    # ââ ææ ââ

    def _fight(self):
        """ä¸è½®ï¼å³æç¤º â åè¿ â ç­æª â ä¾æ¬¡åäººæ¾å¥æ³¢æã"""
        for frame in self.loop(30, raise_if_time_out=False):
            if self._buff_visible(frame):
                break
        self.click(*cfg.BUFF_CLOSE)
        self.sleep(1.0)

        self.log_info("ååèµ°å°åæ±")
        self.send_key("w", down_time=float(self.config.get("åè¿æ¶é¿(ç§)", 3.0)))
        self.sleep(0.5)

        for frame in self.loop(30, raise_if_time_out=False):
            if self._enemy_present(frame):
                break
        self.sleep(0.8)

        self.log_info("ä¾æ¬¡åäººæ¾å¥æ³¢æ")
        for key, wait in cfg.SKILL_SEQUENCE:
            self.send_key(key)
            self.sleep(wait)
        self.sleep(1.5)

    def _retry(self):
        self.send_key("esc")
        self.sleep(1.5)
        self._click_template(FeatureList.silver_retry)
        self.sleep(cfg.ROUND_READY)

    def _leave(self):
        """ä»æ¶åºæåé¡µç¹å·¦ä¸è§åå½¢å¾æ éåºå¯æ¬ã"""
        self.send_key("esc")
        self.sleep(1.5)
        self.click(*cfg.EXIT_ICON)
        self.sleep(1.5)

    # ââ å¥å£ ââ

    def run(self):
        rounds = int(self.config.get("éå¤æ¬¡æ°", 15))
        self.ensure_main()
        self.info_set(self.tr("å·²å®æ"), 0)
        self._enter_stage()
        self._start_round()
        for i in range(rounds):
            self._fight()
            if i + 1 < rounds:
                self._retry()
            self.info_set(self.tr("å·²å®æ"), i + 1)
            self.log_info(f"ç¬¬ {i + 1}/{rounds} è½®å®æ")
        self._leave()
        self.ensure_main()
        self.log_info("å¥æ³¢ç»çº§å®æ")
