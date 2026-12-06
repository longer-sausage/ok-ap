"""自动奇波练级的界面常量。所有坐标基于 1920×1080 游戏客户区，统一用比例表示。

流程：F4 委托 → 星协集会 → 日渡尘影 → 塑流圆影 → 预设编队 → 开始挑战
→ 关卡内放奇波技 → ESC 重新挑战本间，循环，最后从时序暂停页退出。
"""

import re

# ── 模板名（assets/templates/silver_*.png）──
TAB_SOCIETY = "silver_tab_society"
CARD_ABYSS = "silver_card_abyss"
SHOP = "silver_shop"
TEAM_BTN = "silver_team_btn"
START_BTN = "silver_start_btn"
RETRY = "silver_retry"

# ── 固定点击点（比例坐标，按实际客户区缩放）──
CARD_SULIU = (0.1432, 0.4861)   # 日渡尘影总界面左侧「塑流圆影」卡片
LEVEL_1 = (0.1563, 0.2500)      # 关卡列表最左的「塑流圆影 I」
EXIT_ICON = (0.1797, 0.6778)    # 时序暂停页左下角圆形退出图标
BUFF_CLOSE = (0.5000, 0.2778)   # 关掉「星沙颂痕」提示：点上方空白

# 关卡列表横向拖动：从左边往右拖，把内容向右推，让第 I 张露出到最左
LEVEL_DRAG = (0.2188, 0.4444, 0.7292, 0.4444)
LEVEL_DRAG_TIMES = 3

# ── 预设编队列表（比例坐标）──
TEAM_ROW_X = 0.1927
TEAM_ROW_FIRST_Y = 0.2361
TEAM_ROW_PITCH = 0.1667
TEAM_VISIBLE_ROWS = 4

# ── OCR 区域（比例坐标）──
# 关卡内左上角挑战目标。文本判定用正则：find_boxes_by_name 对字符串是整串相等，
# 只有正则才做 search（见上游 PR #89 的教训）。
OBJECTIVE_BOX = (0.012, 0.110, 0.350, 0.150)
ENEMY_MARK = re.compile("击败所有敌人")
# buff 提示条区域
BUFF_BOX = (0.18, 0.42, 0.60, 0.62)
BUFF_MARK = re.compile("星沙颂痕")

# ── 等待 ──
ENTER_ANIM = 5.0  # 塑流圆影 / 日渡尘影 切换动画
ROUND_READY = 3.0  # 重新挑战本间后回到关卡的等待

# 奇波技序列：切人 → 放技
SKILL_SEQUENCE = (("1", 0.6), ("q", 1.2), ("2", 0.6), ("q", 1.2), ("3", 0.6), ("q", 1.2))
