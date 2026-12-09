"""自动奇波练级的界面常量。坐标基于 1920×1080 游戏客户区，统一用比例表示。

流程：F4 委托 → 星协集会 → 日渡尘影 → 塑流圆影 → 预设编队 → 开始挑战
→ 关卡内放奇波技 → ESC 重新挑战本间，循环，最后从时序暂停页退出。

模板名统一在 FeatureList 注册、由 ok_templates 源标注导出；
OCR 匹配文本放在 assets/lang/silver_farm.json，通过 self.lang.silver_farm 读取。
"""

# ── 固定点击点（比例坐标，按实际客户区缩放）──
CARD_SULIU = (0.1432, 0.4861)   # 日渡尘影总界面左侧「塑流圆影」卡片
LEVEL_1 = (0.1563, 0.2500)      # 关卡列表最左的「塑流圆影 I」
EXIT_ICON = (0.1797, 0.6778)    # 时序暂停页左下角圆形退出图标
BUFF_CLOSE = (0.5000, 0.2778)   # 关掉「星沙颂痕」提示：点上方空白

# 关卡列表横向拖动：从左往右拖，把内容向右推，让第 I 关露出到最左
LEVEL_DRAG = ((0.2188, 0.4444), (0.7292, 0.4444))
LEVEL_DRAG_TIMES = 3

# ── 预设编队列表（比例坐标）──
TEAM_ROW_X = 0.1927
TEAM_ROW_FIRST_Y = 0.2361
TEAM_ROW_PITCH = 0.1667
TEAM_VISIBLE_ROWS = 4

# ── OCR 区域（比例坐标）──
# 匹配文本见 assets/lang/silver_farm.json
OBJECTIVE_BOX = (0.012, 0.110, 0.350, 0.150)  # 关卡内左上角挑战目标
BUFF_BOX = (0.18, 0.42, 0.60, 0.62)           # buff 提示条

# ── 等待 ──
ENTER_ANIM = 5.0   # 塑流圆影 / 日渡尘影 切换动画
ROUND_READY = 3.0  # 重新挑战本间后回到关卡的等待
WAIT_TIMEOUT = 30  # OCR 等待上限（秒）

# 奇波技序列：切人 → 放技
SKILL_SEQUENCE = (("1", 0.6), ("q", 1.2), ("2", 0.6), ("q", 1.2), ("3", 0.6), ("q", 1.2))
