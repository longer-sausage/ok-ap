"""奇波管理：按「工作模式」切换三种互斥、各自单独运行的奇波管理方式。

识别全部来自实时游戏画面（六维等级、锁定状态、名字、闪光星、筛选面板按钮），
不使用任何用户提供的截图做模板。坐标以 800x450 为基准，运行时按分辨率换算。

模式一「属性/名字管理」（默认）：
- 从当前页扫到第 N 页；六维任一项达标、或名字命中即锁定。名字支持前缀匹配
  （填"森彩灵蝶"命中"星彩森彩灵蝶"）、繁简互转、英文忽略大小写；可用周本
  （阿玛尔蒂亚、柯瑞夏）、珍迹（绒心布里尼、星云伊欧）预设。
- 默认绝不解锁；仅在显式开启双重确认后，才解锁"未达标且非奇特、名字未命中、
  且不在永不解锁名单"的奇波。画面无法区分锁定来源，故手动锁定或想保留的奇波
  需填入「永不解锁名单」；解锁前必须成功读到名字并核对名单，读不到就跳过。
- 奇特奇波（单独闪光/单独异色/闪光星彩/闪光异色等全部组合）防呆：无论属性
  是否达标都强制上锁——即使被筛选清理或手动解锁过，属性管理也会重新锁上，
  防止珍贵奇波被误解锁后遗漏。已是锁定态则保持，不重复点击。
- 名字匹配仅保证简中汉字稳定（opencc t2s + 英文大小写）；日文假名/日文服务器
  OCR 不保证，不建议依赖。

模式二「筛选清理」：
- 通过游戏内筛选面板（漏斗）选「所有小屋」+ 特殊类型（异色/星彩），逐格扫描：
  详情首位有金色闪光星 = 闪光异色/星彩（保留锁定），确认无闪光 = 单独异色/星彩
  （解锁）；图标读不到视为识别不确定，跳过解锁。解锁前还要二次确认筛选类型，
  不能只凭通用「奇波筛选中」提示。
  筛选列表往下滑到底自动停止（下滑前后网格帧差极小即视为到底）。
- 点击目标来自实时帧检测的每个奇波「等级数字牌」中心，而非固定行坐标：下滑后
  网格平移、底行奇波较矮都能准确命中，且只点检测到的位置，绝不点空气。
- 面板滚动位置不固定，用 OCR 按文字定位按钮；识别不到就往上滑面板继续找。
- 涉及解锁，需同时开启「解锁单独异色/星彩」+「我已了解解锁风险」才运行，
  运行时再告警一次。此模式无「扫描页数」配置。

模式三「奇波进化」：
- 逐页扫描网格卡片右上角的红色「可进化」圆点，点红点选中该奇波；详情面板
  名字栏左侧的圆形图标为「棕圆+青黄闪电」= 可进化，「灰白火焰」= 不可进化。
- 点进化图标 -> 弹「奇波成长」确认框 -> 点确认 -> 进化过场动画 -> 回到详情后
  复查图标：部分奇波可进化两次，仍可进化就继续点，直到不可进化。结果分别统计
  「已请求/已证实完成/结果未知」，超时或未观察到过场不计入已完成。
- 本页红点处理完点右箭头翻到下一页，最后一页（翻页前后网格无变化）停止。
- 进化不可逆，需同时开启「执行奇波进化」+「我已了解进化不可逆风险」才运行，
  运行时再告警一次。此模式无「扫描页数」配置。
"""

from __future__ import annotations

import re

import cv2
import numpy as np
from ok import WaitFailedException

try:
    import opencc

    _T2S = opencc.OpenCC("t2s")  # 繁体 -> 简体，统一名字比较
except Exception:  # opencc 不可用时退化为仅去空白/大小写归一
    _T2S = None

from src.core.base_game_task import BaseGameTask
from src.icons import Icons

# 工作模式：三种模式互斥，各自单独运行、不联动。
# key 保留 ⚠️ 前缀以兼容用户已保存的配置；界面文案通过 i18n 去掉警示符号。
WORK_MODE_KEY = "⚠️工作模式"
MODE_ATTR = "属性/名字管理"
MODE_CLEAN = "筛选清理"
MODE_EVOLVE = "奇波进化"
WORK_MODES = (MODE_ATTR, MODE_CLEAN, MODE_EVOLVE)

# 属性模式每格扫描结果：分别报告上锁/解锁，避免把两种方向的变更都算成「已锁定」。
SLOT_LOCKED = "locked"
SLOT_UNLOCKED = "unlocked"
SLOT_UNCHANGED = ""


# 进化结果：数值=已证实完成次数；requested/unknown 供安全恢复核对游戏状态。
# 继承 int 保持既有调用方（``count += result``）与测试兼容。
class EvolveResult(int):
    requested: int
    unknown: int

    def __new__(cls, confirmed: int, requested: int, unknown: int) -> EvolveResult:
        obj = super().__new__(cls, confirmed)
        obj.requested = requested
        obj.unknown = unknown
        return obj


# 筛选清理模式配置项。
FILTER_TYPE_KEY = "清理类型"
FILTER_UNLOCK_KEY = "⚠️解锁单独异色/星彩"  # 与属性模式的解锁开关分开，避免串台
# 独立 key 避免与属性模式的「我已了解解锁风险」串台；界面文案由 i18n 显示为同名。
FILTER_CONFIRM_KEY = "⚠️我已了解清理风险"
# 名字保护名单：这些名字的奇波会被强制上锁（即使单独异色/星彩也不解锁）。
# 与属性模式的 NAME_CONFIG_KEY 分开，避免两种模式串台。
# key 保持"不解锁"措辞不变，避免已填名单的用户配置丢失；描述里明确"强制上锁"。
FILTER_NAME_KEY = "名字保护（逗号分隔，不解锁）"
FILTER_TYPES = ("异色", "星彩", "异色和星彩")
BOTH_TYPES = "异色和星彩"
# 奇波进化二次确认：进化不可逆，需同时开启「执行进化」+「我已了解风险」才运行。
EVOLVE_ENABLE_KEY = "⚠️执行奇波进化"
EVOLVE_CONFIRM_KEY = "⚠️我已了解进化不可逆风险"

# 配置键与 OCR 区域一一对应。坐标以 800x450 为基准，运行时按分辨率换算。
STAT_KEYS = ("生命", "攻击", "防御", "破韧值", "暴击率", "超限强度")
GRADE_OPTIONS = ("关闭", "D", "C", "B", "A", "S", "SS", "SSS")
GRADE_RANK = {grade: rank for rank, grade in enumerate(GRADE_OPTIONS)}
# 按名字上锁：用户填的名字用中文逗号或英文逗号分隔。
NAME_CONFIG_KEY = "按名字上锁（逗号分隔）"
# 永不解锁名单：用户手动锁定、想保留的奇波填这里。这是可验证的解锁保护规则——
# 画面只能看到「当前是否锁定」，无法区分锁定来源，故不假称「手动锁定自动除外」，
# 而是由用户显式列出受保护个体，解锁前逐一核对（审查意见）。
NEVER_UNLOCK_KEY = "永不解锁名单（逗号分隔）"
WEEKLY_BOSS_KEY = "预设：上锁周本奇波"
RARE_PRESET_KEY = "预设：上锁珍迹奇波"
# 周本/珍迹预设名字：必须用各服客户端原文，不能只写简中。
# 审查意见(P1)：日服 OCR 读「アマルテイア」时，只含简中的预设匹配不到，
# 已锁的周本奇波会被当成普通奇波解锁。名字判定与写入复核共用同一份列表。
# 原文来源：i18n_src/game_text.json（幻域兽·阿玛尔蒂亚/柯瑞夏）+ 日服 pet 表
# （アマルテイア/セレーシャ/モフリーネ/ネビュリオン）。归一化会去「·・」并
# 繁转简，因此只需收录各服核心名字， OCR 带前缀（幻域兽/幻域獣）也能命中。
WEEKLY_BOSS_NAMES = (
    "阿玛尔蒂亚",
    "阿瑪爾蒂亞",
    "アマルテイア",
    "柯瑞夏",
    "セレーシャ",
)
RARE_PRESET_NAMES = (
    "绒心布里尼",
    "絨心布里尼",
    "モフリーネ",
    "星云伊欧",
    "星雲伊歐",
    "ネビュリオン",
)

# OCR 常把花体 S/SS/SSS 读成单个 S；字母表用于识别普通等级。
_GRADE_RE = re.compile(r"^(SSSS|SSS|SS|S|[A-D])")
# 页码固定为左下角标题开头的两位数字（可改名的是后面的名字，页码不可改）。
# 必须锚定文本开头：像「仓库16」这类标题里出现的数字不是页码；再取前两位，
# 使「16 123」「08123」仍只解析出 16 / 8。页码体系 01-80，越界一律 None。
_PAGE_RE = re.compile(r"^(\d+)")
_PAGE_MIN, _PAGE_MAX = 1, 80

# 六维标签+数值在详情面板上的位置（800x450 基准）：
# 生命在上、攻击在右上、防御在右下、破韧在下、暴击在左下、超限在左上。
_GRADE_BOXES = {
    "生命": (548, 115, 583, 135),
    "攻击": (587, 144, 633, 171),
    "防御": (579, 198, 619, 221),
    "破韧值": (525, 217, 563, 240),
    "暴击率": (479, 190, 527, 213),
    "超限强度": (475, 148, 523, 171),
}
# 锁定图标：金色实心为已锁定，灰色为未锁定。
_LOCK_BOX = (642, 58, 664, 79)
_LOCK_CLICK = (653, 70)
# 奇波名字栏：详情面板顶部深色圆角条（名字 + 铅笔图标 + 等级数字）。
# 实机 x[1265,1500) y[140,187) 换算 800x450 基准约 (527,58,625,78)。
# 右边界特意停在等级数字前，只读名字；det=False 单行识别结果如"星彩雷灵仔"。
_NAME_BOX = (527, 58, 625, 78)
# 详情顶部信息框（战斗力 + 名字 + 等级）：用于确认点击后详情已稳定显示某只奇波。
# 注意战斗力（如 9198）不是唯一编号，相邻同种奇波可能战力相同，故不用它判"是哪一只"；
# 进化模式只需确认详情有有效名字即可，不依赖任何唯一标识。
_DETAIL_TOP_BOX = (490, 15, 640, 95)
# 奇特图标行：详情面板顶部"等级+数值"右侧，闪光(金)/异色(淡紫兔)/星彩(蓝紫圆)
# 三个图标从固定起点紧凑排列（有几个就排几个）。普通奇波该区域为纯背景色，
# 无任何彩色像素；有任一奇特图标时出现高饱和彩色像素。实机校准：
# 原图 x[1495,1575) y[98,142)，换算 800x450 基准约 (623,41,656,59)。
# 样本实测：普通奇波彩色像素=0，奇特（含异色低饱和淡紫）>800，阈值取 30。
_RARE_ICON_BOX = (623, 41, 656, 59)
_RARE_ICON_MIN = 30  # 高饱和彩色像素数阈值，超过即判定为奇特奇波

# ── 筛选清理模式专用常量 ──
# 详情顶部图标行「第一位」图标（闪光星所在位）。基准 800x450。
# 实机：原图 x[1490,1535) y[95,150) 换算约 (621,40,640,63)。
# 图标紧凑左对齐：有闪光星时它占据首位（金色 H8-35），无闪光星时首位是
# 异色兔头(淡紫)/星彩调色板(蓝紫)，金色像素为 0。
_FLASH_BOX = (621, 40, 640, 63)
_FLASH_GOLD_MIN = 50  # 金色像素超过此值判定为闪光（实机有星≈374，无星=0）
# 图标至少要有这么多彩色像素，才认为「图标可读」；否则是识别不确定，
# 不能当成「确认不闪光」而直接解锁（审查意见）。
_FLASH_EVIDENCE_MIN = 10
# 网格 ROI（基准），用于下滑到底的帧差判定；只取左侧网格，避开右侧详情面板立绘动画。
_GRID_ROI = (42, 40, 479, 375)
_GRID_DIFF_MEAN = 3.0  # 到底时 mean≈0.5，滚动时≈35
_GRID_DIFF_COUNT = 20000  # 到底时 changed≈6k，滚动时≈36万
# 漏斗筛选按钮（基准）：原图约 (530,1000)。
_FUNNEL_CLICK = (221, 417)
# 筛选面板可滚动区域中心（基准），用于滚轮定位。
_PANEL_SCROLL = (688, 222)
# 筛选面板 OCR 区域（基准）：右侧面板。
_PANEL_BOX = (517, 25, 800, 425)
# 筛选完成后关闭面板的返回箭头（基准）：原图约 (1872,30)。
_BACK_CLICK = (780, 12)
# OCR 按钮文本用包含匹配，容忍识别里混入的杂字（如「早彩」也是「星彩」）。
_TEXT_PATTERNS = {
    "所有小屋": re.compile(r"所有小屋"),
    "异色": re.compile(r"异色"),
    "星彩": re.compile(r"星彩|早彩"),
    "闪光": re.compile(r"闪光"),
    "确认": re.compile(r"确认"),
    "筛选中": re.compile(r"(?:奇波)?筛选中"),
}
# 特殊奇波类型行的三个按钮：核对目标选中、其它未选中（唯一生效类型）。
_FILTER_TYPE_BUTTONS = ("异色", "星彩", "闪光")
# 画面 OCR 文本到 assets/lang/kibo_hut.json 语义化键的映射（审查意见 P2）：
# 游戏/脚本语言可不同，识别时取五语言匹配规则；UI 提示仍走 self.tr()。
_OCR_LANG_KEYS = {
    "所有小屋": "all_huts",
    "异色": "shiny",
    "星彩": "star_color",
    "闪光": "flash",
    "确认": "confirm",
    "筛选中": "filtering",
    "点击继续": "click_continue",
    "点击结束": "click_end",
}
# 页码框：从锁定图标右侧起，只覆盖"NN 名字"标题行。起点 x=45 跳过锁定图标
# （旧值 x=25 会把图标 OCR 成 '8'，与页码拼成 '815...' 导致页码识别错误）。
# 名字可任意改名/含数字/留空，均不影响：页码始终是开头两位数字。
_PAGE_BOX = (45, 406, 150, 428)
# 奇波小屋入口图标（右上角兔子，对应默认快捷键 P）。图标右上角红点有时不出现，
# 故不依赖红点定位，用固定相对坐标点击；是否进入成功一律以左下角页码为准。
_HUT_ICON_CLICK = (742, 20)
# 入口可见性检测区：围绕右上角兔子图标。只做"有内容/非纯色"判断，
# 不使用截图模板；空帧、加载帧或来源消失时一律不发送入口输入。
_HUT_ICON_BOX = (722, 4, 764, 40)
# 奇波格子中心（800x450 基准，6 列 x 5 行）。属性模式沿用此坐标（已实机验证）。
_GRID_COLUMNS = (67, 137, 208, 278, 348, 419)
_GRID_ROWS = (59, 133, 208, 282, 356)
# 筛选清理专用：不再用固定行坐标点击。
# 实机根因：旧代码按固定行（46/114/182/250/314/382 = 立绘中心）点击，但奇波下方
# 的「等级数字牌」实际在 y≈90/158/226/294/362。下滑后整块网格会平移任意距离，
# 固定行坐标就会点错格；最底行较矮的奇波立绘够不到固定行，也会被"点空气"。
# 现在从实时帧检测每个数字牌中心（深色横条 + 白色数字），据此逐只点击：
# 下滑后重新检测即可自动跟随，矮奇波只要有数字牌就能命中，没数字牌就不点。
_CLEAN_GRID_COLUMNS = _GRID_COLUMNS  # 列位置稳定，仍用于按列聚类；行完全动态检测
_CLEAN_GRID_ROWS = (46, 114, 182, 250, 314, 382)  # 保留仅作配置展示/兼容，点击不再使用
# 数字牌检测 ROI（基准）：覆盖网格，避开右侧详情面板与底部工具栏。
_BADGE_DETECT_ROI = (42, 40, 479, 415)
# 数字牌深色条像素：低饱和深灰（实机 S<80、V<150，空格/草地不满足）。
_BADGE_DARK_V = 150
_BADGE_DARK_S = 80
# 每列数字牌检测窗口（基准）：相对列中心左 15、右 30、上下 ±6。
# 数字牌在立绘右下方，窗口偏右覆盖等级圈+数字条；窄高度只取数字牌那一行。
_BADGE_CELL_LEFT = 15
_BADGE_CELL_RIGHT = 30
_BADGE_CELL_HALF_H = 6
# 单格深灰占比阈值：实机有数字牌约 0.18-0.45，空格/草地接近 0。
_BADGE_CELL_DARK_MIN = 0.18
# 数字牌格子内最小灰度极差：暗底+亮数字才有此对比，纯色灰屏为 0（防误检）。
_BADGE_CELL_CONTRAST_MIN = 60
# 相邻两行数字牌的间距（基准像素）：实机约 68px，用于搜索整块网格的行相位。
_BADGE_ROW_SPACING = 68
# 点击点相对数字牌中心的上移量（基准）：落在立绘/底座上，属于整张奇波卡片。
_BADGE_CLICK_UP = 20
# 选中卡片高亮检测：实机点中后该卡背景出现淡青色矩形高亮（H75-105、中低饱和、
# 高亮度），相邻未选中卡片 cyan 占比约 0-5%，选中的约 18-38%。用「选中状态」而非
# 名字变化判断点击是否生效，同名不同个体也能逐只处理（审查意见）。
_SELECT_CARD_HALF_W = 30
_SELECT_CARD_TOP = 50
_SELECT_CARD_BOTTOM = 5
_SELECT_CARD_CYAN_MIN = 0.12
_SELECT_CARD_LIGHT_MIN = 0.15
# 筛选面板类型按钮选中态：实机选中按钮灰度<110 占比≈0.275，未选中=0.000。
_FILTER_BTN_DARK_MIN = 0.10
# 类型按钮 OCR box 向四周扩展的基准像素，让裁剪覆盖整个按钮（含深色背景）。
_FILTER_BTN_PAD = 8
# 「所有小屋」点完回读选中态的重试次数：每次回读失败则向上滑再点再读。
_ALL_HUTS_RETRY = 3
# 格子中心检测框半宽（基准）：约 ±20，覆盖立绘主体、避开相邻格与等级牌。
_SLOT_DETECT_HALF = 20
# 有奇波判定：格子中心深色描边像素占比阈值。实机空格严格 0%，有奇波最低 1.5%、
# 多数 8-25%，取 1% 可稳定区分（见 tests/test_kibo_filter_clean.py）。
_SLOT_DARK_MIN = 0.01
# 网格停稳判定：滚动动画结束后相邻帧网格 ROI 的 mean/changed 都极小。
_GRID_STABLE_MEAN = 0.6
_GRID_STABLE_COUNT = 2000

# ── 奇波进化模式专用常量 ──
# 可进化红点：奇波卡片右上角的小红色圆形感叹号（实机帧直径约 14-15px，
# 面积 70-110，高饱和红 H<12 或 H>170、S>140、V>150）。点红点本身即可选中
# 该奇波并让详情面板出现进化图标（已实机验证：点 6823 红点详情切到 6823）。
# 检测限定在网格区（避开详情面板与底部栏），返回基准 800x450 坐标。
_EVO_DOT_ROI = (0, 0, 500, 396)  # 基准：帧 x<1200,y<950 对应范围
_EVO_DOT_AREA_MIN = 60
_EVO_DOT_AREA_MAX = 130
_EVO_DOT_WHITE_MIN = 11
_EVO_DOT_WHITE_MAX = 22
# 详情面板「进化图标」区（基准）：名字栏左侧圆形图标。实机帧 (1195-1265,120-205)
# 换算基准约 (498,50,527,85)。可进化=棕圆+青/黄闪电（青 H75-105、黄 H18-40 高饱和），
# 不可进化/最终阶段=棕圆+白火焰（没有青色闪电）。
# 实测可进化 cyan≈123-179/yellow≈18-215；二次进化图标信号会明显变弱
# （实机截图 cyan≈21/yellow≈7，仍清晰可见青黄闪电）；不可进化 cyan≈0-2。
# 注意：图标底色本身就是棕色，部分奇波的棕圆在高光下会产生 yellow≈30+，
# 因此绝不能用「青+黄合计」单阈值判定——这会把最终阶段奇波误判为可进化。
# 判据：青色闪电必须达标（最终阶段/不可进化均接近 0），黄色只需少量佐证，
# 不能把黄色阈值设高，否则会漏掉二次进化。
_EVO_ICON_BOX = (497, 50, 528, 86)
_EVO_ICON_CLICK = (512, 68)  # 基准：进化图标中心（帧约 1222,162），点它触发进化
_EVO_ICON_CYAN_MIN = 10  # 青色闪电像素最低数（最终阶段/不可进化均为 0-2）
_EVO_ICON_YELLOW_MIN = 3  # 黄色闪电最低佐证（只排除「只有棕底」的假阳性）
# 「奇波成长」确认弹窗：白色圆角框 + 标题 + 底部「取消/确认」两按钮。
# 标题 OCR 必须用足够大的区域：ONNX 检测模型对裁剪过小的弹窗框识别会返回空，
# 实测上半屏 (0,0)-(1920,540) 或整帧能稳定读到「奇波成长」。故这里用相对坐标
# x=0..1, y=0..0.5 的上半屏区域，而不是只圈标题的小框。
_EVO_DIALOG_OCR_X = (0.0, 0.0, 1.0, 0.5)
_EVO_DIALOG_TITLE = "奇波成长"
# 审查意见(P1)：名字栏（基准 y≈61，归一化 y≈0.13）也可能 OCR 出「奇波成长」。
# 必须核对弹窗标题/正文/确认按钮各自的位置，不能把任意位置的同名文字当弹窗。
# 实测 evo_confirm_dialog.png(1920x1080)：标题 y≈0.40、正文 y≈0.46、
# 底部确认按钮中心 (1257,660)≈(0.65,0.61)。以下为归一化相对位置带。
_EVO_DIALOG_TITLE_Y = (0.28, 0.52)
_EVO_DIALOG_BODY_Y = (0.35, 0.58)
_EVO_DIALOG_CONFIRM_Y = (0.55, 0.72)
_EVO_DIALOG_CONFIRM_X = (0.52, 0.86)
# 实测帧(1920x1080)中「确认」按钮中心 (1257,660)、「取消」(959,661)，
# 换算基准 800x450 即 (524,275)/(400,275)。旧值 (290,140) 落在弹窗空白区，点不到按钮。
_EVO_CONFIRM_CLICK = (524, 275)
_EVO_CANCEL_CLICK = (400, 275)
# 进化动画过场：不同奇波颜色各异（实见过深绿、橙红等），不能用固定色相判断。
# 颜色无关判据：动画满屏高饱和，全屏饱和度均值远高于普通界面。
# 实机：普通小屋/弹窗 sat_mean≈25-28，进化动画 sat_mean≈134。
_EVO_ANIM_SAT_MEAN_MIN = 70  # 全屏饱和度均值阈值（颜色无关）：动画远高于普通 UI
_EVO_ANIM_SAT_MIN = 0.55  # 兼容旧的高饱和橙红像素占比阈值
# 进化结果页底部的推进文字：实测帧中心 (956,1022) → 基准 (399,426)。
# 结果页有多屏，文字可能是「点击继续」或「点击结束」；逐屏 OCR 确认后再点，
# 文字消失即停，绝不盲点（否则会误触小屋设置等按钮）。
_EVO_CONTINUE_CLICK = (399, 426)
_EVO_CONTINUE_TEXTS = ("点击继续", "点击结束")
# 翻页右箭头（基准）：帧约 (1090,490)。点一次翻到下一页小屋。
_EVO_NEXT_PAGE_CLICK = (454, 204)
_EVO_MAX_PAGES = 80  # 安全上限覆盖支持的全部 80 页；正常仍由翻页无变化条件提前停止

# 花体等级判定：SSS 花体带紫/粉色（HSV H 130-179），S/SS 为金色（H 8-30）。
# 金色花体带深棕色描边，而数值是纯金色细线；用描边宽度区分 S/SS 可避开数值干扰。
# 基准分辨率 800x450 下，实测单 S 描边宽约 6.7，SS 约 11.2。
_PURPLE_MIN = 60  # 紫色像素数超过此值判定为 SSS
_SS_WIDTH_BASE = 8.5  # 深棕描边宽度基准（800x450），超过判为 SS
_OUTLINE_BLANK = 3  # 花体描边连续断开的列数阈值，超过则视为花体结束（其后是数值）


def parse_grade(text: str) -> str | None:
    """从 OCR 文本开头提取等级，例如 ``S1,970`` -> ``S``。"""
    match = _GRADE_RE.match(text.strip())
    if not match:
        return None
    grade = match.group(1)
    return "S" if grade == "SSSS" else grade


def glyph_outline_width(pixels: np.ndarray) -> int:
    """返回花体左侧深棕描边的连续宽度（像素列数），不含右侧数值。

    金色花体（S/SS）有一圈深棕色描边，而数值是纯金色细线、无此描边。
    从最左描边列起累计，遇连续 ``_OUTLINE_BLANK`` 列无描边即视为花体结束。
    """
    b, g, r = cv2.split(pixels.astype(int))
    outline = (r > 60) & (r < 160) & (g > 30) & (g < 110) & (b < 80) & (r > g + 15) & (g > b + 10)
    proj = outline.sum(axis=0)
    cols = np.where(proj >= 2)[0]
    if not len(cols):
        return 0
    start = int(cols[0])
    end = start
    blank = 0
    for i in range(start, proj.shape[0]):
        if proj[i] < 2:
            blank += 1
            if blank >= _OUTLINE_BLANK:
                break
        else:
            blank = 0
            end = i
    return end - start + 1


def grade_from_pixels(text: str, pixels: np.ndarray, scale: float) -> tuple[str | None, str]:
    """结合 OCR 文本与花体像素判定等级。

    返回 ``(等级, 原始OCR文本)``。OCR 常把花体 S/SS/SSS 读成单个 ``S``，
    此时用花体像素还原等级：紫色花体为 SSS，否则按深棕描边宽度区分 S 与 SS。
    描边特征不受右侧金色数值干扰，解决了数值紧贴花体时误判为 SS 的问题。

    ``scale`` 为相对 800x450 基准的缩放系数（当前分辨率宽度 / 800）。
    """
    raw = text.strip()
    grade = parse_grade(raw)
    if pixels is None or pixels.ndim != 3 or pixels.shape[2] < 3:
        return grade, raw
    hsv = cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV)
    h, sat, value = cv2.split(hsv)
    colorful = (sat > 70) & (value > 100)
    purple = int(np.count_nonzero(colorful & (h >= 130) & (h <= 179)))
    width_base = glyph_outline_width(pixels) / scale
    # 只有 OCR 读到 S 开头、或 OCR 只读到数字(花体被漏读)时，才用像素兜底。
    # 普通等级 A-D 直接信任 OCR。
    if grade not in ("S", None):
        return grade, raw
    if purple > _PURPLE_MIN:
        return "SSS", raw
    if width_base <= 0:
        return grade, raw
    return ("SS" if width_base >= _SS_WIDTH_BASE else "S"), raw


def _in_band(value: float, band: tuple[float, float]) -> bool:
    """归一化坐标是否落在 [lo, hi] 区间内（含端点）。"""
    return band[0] <= value <= band[1]


def parse_page(text: str) -> int | None:
    """从标题 OCR 文本提取页码，例如 ``08 奇波小屋`` -> ``8``。

    小屋名字可被玩家任意改名（文字、数字、留空均可），页码固定是标题开头
    两位数字。这里只取文本开头连续数字的前两位，并校验 01-80 范围，因此：
    - ``16 123`` / ``08123``（名字改为数字、OCR 去空格）-> 16 / 8
    - ``08奇波小屋`` -> 8
    - ``仓库16``（数字不在开头）-> None
    - ``99``（越界）-> None
    - ``允许完全访问``（无页码的噪声）-> None
    """
    match = _PAGE_RE.match(text)
    if not match:
        return None
    digits = match.group(1)
    # 页码体系为 01-80，最多两位；多出的数字属于改名后的名字。
    page = int(digits[:2])
    return page if _PAGE_MIN <= page <= _PAGE_MAX else None


def matches_requirement(grades: dict[str, str], requirement: dict[str, str]) -> bool:
    """任一项达到设定等级即返回 True；设为「关闭」的项不参与判定。"""
    return any(
        grade in GRADE_RANK
        and requirement.get(stat, "关闭") != "关闭"
        and GRADE_RANK[grade] >= GRADE_RANK[requirement[stat]]
        for stat, grade in grades.items()
    )


def normalize_name(text: str) -> str:
    """归一化名字用于比较：繁体转简体、英文小写、去空白与常见噪声。

    - 繁中玩家填「阿瑪爾蒂亞」与简中「阿玛尔蒂亚」视为同一只；
    - 英文忽略大小写与空格；
    - 日文假名/日文服务器 OCR 不保证，不建议依赖名字锁定。
    铅笔图标/性别符号等 OCR 噪声一并去掉。
    """
    if not text:
        return ""
    if _T2S is not None:
        text = _T2S.convert(text)
    text = text.lower()
    # 去空白、重命名铅笔、性别符号与常见标点。
    return re.sub(r"[\s✎✏♀♂·・.,，。!！?？\-_/\\'\"()（）]", "", text)


def parse_name_targets(text: str) -> list[str]:
    """解析用户填入的名字列表，中文逗号「，」与英文逗号「,」都可分隔。

    空项被忽略；返回值已归一化，供子串匹配使用。
    """
    if not text:
        return []
    return [name for part in re.split(r"[,，]", text) if (name := normalize_name(part))]


def slot_action(ok: bool, action: str) -> str:
    """把底层 点击是否产生变更 转换成可分别统计的槽位动作。"""
    return action if ok else SLOT_UNCHANGED


def name_matches(ocr_name: str, targets: list[str]) -> bool:
    """OCR 名字命中任一目标即 True；用子串匹配以兼容前缀。

    例如目标「森彩灵蝶」能命中「星彩森彩灵蝶」「异色森彩灵蝶」。
    """
    normalized = normalize_name(ocr_name)
    return bool(normalized) and any(target in normalized for target in targets)


def locked_from_pixels(pixels: np.ndarray | None) -> bool:
    """锁定图标区域的金色像素数量超过阈值时判定为已锁定。"""
    if pixels is None or pixels.ndim != 3 or pixels.shape[2] < 3:
        return False
    gold = (pixels[:, :, 2] > 190) & (pixels[:, :, 1] > 120) & (pixels[:, :, 0] < 120)
    return int(np.count_nonzero(gold)) > 30


def is_rare_from_pixels(pixels: np.ndarray | None) -> bool:
    """奇特图标行出现彩色像素即判定为奇特奇波（异色/闪光/星彩任一）。

    三种图标（金色闪光星、淡紫兔子异色、蓝紫渐变星彩）都会在该区域产生
    高饱和彩色像素；普通奇波的该区域是纯背景灰绿色，彩色像素为 0。实机
    样本：普通=0，奇特大都>800（含饱和度较低的淡紫异色），阈值 30 可覆盖
    单独异色/闪光/星彩及闪光异色、闪光星彩等全部组合。
    """
    if pixels is None or pixels.ndim != 3 or pixels.shape[2] < 3:
        return False
    hsv = cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV)
    # 宽松阈值覆盖淡紫异色（饱和度均值约 77，个别低至 26）。
    colorful = (hsv[:, :, 1] > 25) & (hsv[:, :, 2] > 80)
    return int(np.count_nonzero(colorful)) > _RARE_ICON_MIN


def flash_state_from_pixels(pixels: np.ndarray | None) -> bool | None:
    """筛选清理：首位图标状态。True=闪光，False=确认无闪光，None=识别不确定。

    审查意见：旧实现裁剪无效与「确认不闪光」共用 False，可能把图片读不到
    当成不闪光而解锁受保护奇波。现在图标彩色像素不足时返回 None，调用方
    必须跳过解锁。
    """
    if pixels is None or pixels.size == 0 or pixels.ndim != 3 or pixels.shape[2] < 3:
        return None
    hsv = cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV)
    h, sat, value = cv2.split(hsv)
    colorful = (sat > 25) & (value > 80)
    if int(np.count_nonzero(colorful)) <= _FLASH_EVIDENCE_MIN:
        return None
    gold = (h >= 8) & (h <= 35) & (sat > 60) & (value > 140)
    return int(np.count_nonzero(gold)) > _FLASH_GOLD_MIN


def flash_from_pixels(pixels: np.ndarray | None) -> bool:
    """兼容旧接口：只返回「是否闪光」，不确定按 False 处理。"""
    return flash_state_from_pixels(pixels) is True


def grid_changed(before: np.ndarray | None, after: np.ndarray | None) -> bool:
    """筛选清理：下滑前后的网格画面是否发生实质变化（还有更多奇波可看）。"""
    if before is None or after is None:
        return True
    if before.shape != after.shape:
        return True
    diff = cv2.absdiff(before, after)
    mean = float(diff.mean())
    changed = int(np.count_nonzero(diff.max(axis=2) > 30))
    return mean > _GRID_DIFF_MEAN and changed > _GRID_DIFF_COUNT


def slot_has_kibo(pixels: np.ndarray | None) -> bool:
    """筛选清理：格子中心区域是否存在奇波立绘（深色描边像素占比）。

    实机满屏帧实测：空格子严格 0%，有奇波最低约 1.5%、多数 8-25%；
    草地/纯背景虽然高饱和，但深色（V<110）占比为 0，不会误判。用于点击前
    确认该格确实有奇波，避免固定坐标盲点导致"点空气"。
    """
    if pixels is None or pixels.ndim != 3 or pixels.shape[2] < 3:
        return False
    hsv = cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV)
    dark_ratio = float((hsv[:, :, 2] < 110).mean())
    return dark_ratio > _SLOT_DARK_MIN


def slot_has_number_badge(pixels: np.ndarray | None) -> bool:
    """筛选清理：格子是否带「等级数字牌」（深色圆角条 + 白色数字）。

    每只奇波缩略图下方都有固定的数字牌（如「③ 6785」），空格子该处是纯浅色
    草地，既没有深色条也没有白字。相比深色描边占比，这个信号更可靠：立绘描边
    和草地阴影都可能贡献深色像素，但只有真奇波才有这种「深色底 + 白字」组合。
    用于点击前确认该格确实有奇波，避免点空气。
    """
    if pixels is None or pixels.ndim != 3 or pixels.shape[2] < 3:
        return False
    hsv = cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV)
    value, sat = hsv[:, :, 2], hsv[:, :, 1]
    # 数字牌是深色圆角条（V<110），空格处只有浅色草地（V 高）。
    # 实机满屏帧：有奇波格中心深色占比 15-23%，空格严格 0%，阈值取 3% 稳定分离。
    dark_ratio = float((value < 110).mean())
    # 深色数字牌明确存在（实机 15-23%）：直接判占用。
    if dark_ratio > 0.03:
        return True
    # 弱信号（如半透明/动画帧）时，用深色条内的低饱和浅色数字辅助确认；
    # 草地虽亮但高饱和且无深色底（dark≈0），不会走到这里。
    if dark_ratio > _SLOT_DARK_MIN:
        white = ((value > 190) & (sat < 70)).mean()
        return bool(white > 0.001)
    return False


def selected_card_from_pixels(pixels: np.ndarray | None) -> bool:
    """判断一张奇波卡片是否处于「选中」高亮态（实时画面，非截图模板）。

    实机点中卡片后背景变为淡青色矩形，未选中卡片仍是普通草地。用该状态确认
    点击生效，避免用「详情名字是否变化」判断：同种奇波名字相同，相邻两只点击
    成功后名字不变，会被旧逻辑误判点空气并反复偏移（审查意见）。
    """
    if pixels is None or pixels.size == 0 or pixels.ndim != 3 or pixels.shape[2] < 3:
        return False
    hsv = cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV)
    hue, sat, value = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    cyan = (hue >= 75) & (hue <= 105) & (sat >= 25) & (value >= 150)
    light = (value >= 220) & (sat <= 60)
    # 选中帧实测 cyan≈0.18-0.38、light≈0.25-0.43；未选中 cyan≈0-0.05。
    # 两个条件同时满足，避免蓝色立绘/高饱和草地单方面误判。
    return float(cyan.mean()) >= _SELECT_CARD_CYAN_MIN and float(light.mean()) >= _SELECT_CARD_LIGHT_MIN


def filter_type_selected_from_pixels(pixels: np.ndarray | None) -> bool:
    """筛选面板类型按钮是否为「选中」态（深色高亮），纯画面判据。

    实机证据（dev_frames/special_after_pick.png）：「特殊奇波类型」行中，选中的
    「异色」按钮是深蓝黑底，灰度<110 的像素占比约 0.275；未选中的「星彩」「闪光」
    是白色底，深色占比为 0.000。据此可验证"本轮确实选中了目标类型"，且检查
    其它类型按钮为非选中态即可排除旧筛选条件残留（审查意见）。
    """
    if pixels is None or pixels.size == 0 or pixels.ndim != 3 or pixels.shape[2] < 3:
        return False
    gray = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
    return float((gray < 110).mean()) > _FILTER_BTN_DARK_MIN


def detect_badge_centers(frame: np.ndarray | None) -> list[tuple[float, float]]:
    """筛选清理：从实时帧检测每个奇波的「等级数字牌」中心（800x450 基准坐标）。

    返回按 (行, 列) 排序的 ``[(x, y), ...]``。这是点击目标的唯一来源：数字牌
    一定紧贴奇波卡片，且「没奇波就没数字」，因此只点检测到的位置，绝不会点空气，
    也不受滚动后网格整体平移的影响。

    检测不使用任何用户截图做模板：
    - 数字牌是低饱和深灰横条（S<80、V<150），空格/草地不满足；
    - 6 列位置稳定，行按约 68px 等间距排列，但整体行相位随滚动任意平移。
      因此在 ROI 内搜索行相位：取"命中格子最多"的相位作为当前行网格，再对每个
      (列, 行) 窗口独立判断深灰占比是否达标。这样：
      1. 滚动后相位自动跟随，行位置完全动态；
      2. 矮奇波（立绘小但仍有数字牌）也能命中；
      3. 某行只有 1 只奇波（筛选结果稀疏）也能识别，因为它按格独立判断；
      4. 空格/草地深灰占比接近 0，绝不返回，也就不会点空气。
    """
    if frame is None or frame.ndim != 3 or frame.shape[2] < 3:
        return []
    scale_x = frame.shape[1] / 800.0
    scale_y = frame.shape[0] / 450.0
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    sat, val = hsv[:, :, 1], hsv[:, :, 2]
    dark = ((val < _BADGE_DARK_V) & (sat < _BADGE_DARK_S)).astype(np.uint8)
    # 审查意见(P1)：纯色画面（如加载中的灰屏）每个格子都满足"深灰占比"，
    # 曾被当成 36 张数字牌、触发 288 次空点。真实数字牌是"深色条 + 白色数字"，
    # 格子内必有局部对比（既有暗像素也有亮笔画）。用格子内灰度极差作为必备证据，
    # 纯色/无数字特征的区域一律不得分。
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    _rx1, ry1, _rx2, ry2 = _BADGE_DETECT_ROI

    def cell_score(column: float, y: float) -> float:
        xa = max(0, int((column - _BADGE_CELL_LEFT) * scale_x))
        xb = min(dark.shape[1], int((column + _BADGE_CELL_RIGHT) * scale_x))
        ya = max(0, int((y - _BADGE_CELL_HALF_H) * scale_y))
        yb = min(dark.shape[0], int((y + _BADGE_CELL_HALF_H) * scale_y))
        if xb <= xa or yb <= ya:
            return 0.0
        cell_gray = gray[ya:yb, xa:xb]
        # 必须有足够的局部对比：暗底 + 亮数字，极差至少 _BADGE_CELL_CONTRAST_MIN。
        if int(cell_gray.max()) - int(cell_gray.min()) < _BADGE_CELL_CONTRAST_MIN:
            return 0.0
        return float(dark[ya:yb, xa:xb].mean())

    columns = _CLEAN_GRID_COLUMNS
    best_cells: list[tuple[float, float]] = []
    best_key: tuple[int, float] = (0, 0.0)
    # 搜索行相位（基准像素），步长 0.5 足以把行中心落在数字牌上。
    for phase in np.arange(0, _BADGE_ROW_SPACING, 0.5):
        rows = [round(y, 1) for y in np.arange(ry1 + phase, ry2, _BADGE_ROW_SPACING)]
        cells = [(float(column), y) for y in rows for column in columns if cell_score(column, y) > _BADGE_CELL_DARK_MIN]
        total = sum(cell_score(column, y) for y in rows for column in columns)
        key = (len(cells), total)
        if key > best_key:
            best_key = key
            best_cells = cells
    return sorted(best_cells, key=lambda c: (round(c[1] / 20), c[0]))


def bottom_row_centers(
    centers: list[tuple[float, float]],
    bottom_rows: int | None,
    gap: float = 20.0,
) -> list[tuple[float, float]]:
    """按 y 把数字牌聚成行，只保留最下面 ``bottom_rows`` 行。

    筛选列表每次滚动只上移约 0.7 行（不足一整行），新奇波总是从底部露出。
    因此每屏只扫最下面两排，就能在新行被移出可视区之前反复扫到它：既不漏扫，
    又不用每屏从头把所有行重点一遍。``bottom_rows=None`` 表示全扫（首屏）。
    相邻 y 差不超过 ``gap`` 视为同一行，避免相位抖动把一行拆成两组而漏扫。
    """
    if not centers or bottom_rows is None:
        return centers
    groups: list[list[float]] = []  # 每一行的 y 列表（按 y 递增）
    for _, y in sorted(centers, key=lambda c: c[1]):
        if groups and y - groups[-1][-1] <= gap:
            groups[-1].append(y)
        else:
            groups.append([y])
    bounds = [(g[0], g[-1]) for g in groups[-bottom_rows:]]
    return [c for c in centers if any(lo <= c[1] <= hi for lo, hi in bounds)]


def grid_settled(before: np.ndarray | None, after: np.ndarray | None) -> bool:
    """筛选清理：滚动动画是否已停稳（相邻两帧网格几乎一致）。"""
    if before is None or after is None:
        return False
    if before.shape != after.shape:
        return False
    diff = cv2.absdiff(before, after)
    mean = float(diff.mean())
    changed = int(np.count_nonzero(diff.max(axis=2) > 30))
    return mean < _GRID_STABLE_MEAN and changed < _GRID_STABLE_COUNT


def detect_evolve_dots(frame: np.ndarray | None) -> list[tuple[float, float]]:
    """奇波进化：检测网格卡片右上角的红色「可进化」圆点，返回基准坐标。

    实机校准：红点是高饱和小红圆（帧直径 14-15px、面积 70-110，H<12 或
    H>170、S>140、V>150）。直接点红点即可选中对应奇波并让详情出现进化图标
    （已实机验证）。只取网格区，避开详情面板与底部栏的红色元素。
    """
    if frame is None or frame.ndim != 3 or frame.shape[2] < 3:
        return []
    scale_x = frame.shape[1] / 800.0
    scale_y = frame.shape[0] / 450.0
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    red = (((h < 12) | (h > 170)) & (s > 140) & (v > 150)).astype(np.uint8)
    rx1, ry1, rx2, ry2 = _EVO_DOT_ROI
    ax1, ay1 = int(rx1 * scale_x), int(ry1 * scale_y)
    ax2, ay2 = int(rx2 * scale_x), int(ry2 * scale_y)
    red[:ay1, :] = 0
    red[ay2:, :] = 0
    red[:, :ax1] = 0
    red[:, ax2:] = 0
    n, _, stats, cents = cv2.connectedComponentsWithStats(red, connectivity=8)
    dots: list[tuple[float, float]] = []
    for i in range(1, n):
        _x, _y, w, hgt, area = stats[i]
        if (
            _EVO_DOT_AREA_MIN <= area <= _EVO_DOT_AREA_MAX
            and _EVO_DOT_WHITE_MIN <= w <= _EVO_DOT_WHITE_MAX
            and _EVO_DOT_WHITE_MIN <= hgt <= _EVO_DOT_WHITE_MAX
        ):
            dots.append((float(cents[i][0] / scale_x), float(cents[i][1] / scale_y)))
    return sorted(dots, key=lambda d: (round(d[1] / 20), d[0]))


def evolve_icon_available(frame: np.ndarray | None) -> bool:
    """详情面板进化图标是否可进化：棕圆+青/黄闪电 => True；白火焰 => False。

    实机实测：可进化时青色(H75-105)≈123-179、黄色(H18-40)≈18-215 像素；
    二次进化图标信号更弱（cyan≈21/yellow≈7），不可进化/最终阶段青色仅 0-2。
    图标棕底自身可能贡献 yellow≈30+，所以必须用青色为主判据、黄色只作少量佐证，
    不能用两者合计（旧逻辑因此误点最终阶段奇波），也不能把黄色阈值设高
    （否则二次进化会被漏掉）。
    """
    if frame is None or frame.ndim != 3 or frame.shape[2] < 3:
        return False
    scale_x = frame.shape[1] / 800.0
    scale_y = frame.shape[0] / 450.0
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    x1, y1, x2, y2 = _EVO_ICON_BOX
    ax1, ay1 = int(x1 * scale_x), int(y1 * scale_y)
    ax2, ay2 = int(x2 * scale_x), int(y2 * scale_y)
    hh, ss, vv = h[ay1:ay2, ax1:ax2], s[ay1:ay2, ax1:ax2], v[ay1:ay2, ax1:ax2]
    cyan = int(((hh >= 75) & (hh <= 105) & (ss > 100) & (vv > 120)).sum())
    yellow = int(((hh >= 18) & (hh <= 40) & (ss > 140) & (vv > 140)).sum())
    return cyan >= _EVO_ICON_CYAN_MIN and yellow >= _EVO_ICON_YELLOW_MIN


def evolve_icon_signature(frame: np.ndarray | None) -> tuple[int, int] | None:
    """进化图标的青/黄闪电像素数，作为「进化阶段是否已变化」的可核对信号。

    审查意见(P1)：一帧高饱和过场 + 回到同名详情，不足以证明这一只真的进化了
    （同种奇波名字相同、战力不是编号）。图标的青/黄像素数会随进化阶段改变
    （可进化→信号变化→最终阶段青色归零）。比较确认前后同一只的图标签名，
    是画面能提供的、可验证的"阶段变化"证据。读不到有效帧返回 None。
    """
    if frame is None or frame.ndim != 3 or frame.shape[2] < 3:
        return None
    try:
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    except Exception:
        return None
    h, s, v = cv2.split(hsv)
    scale_x = frame.shape[1] / 800.0
    scale_y = frame.shape[0] / 450.0
    x1, y1, x2, y2 = _EVO_ICON_BOX
    ax1, ay1 = int(x1 * scale_x), int(y1 * scale_y)
    ax2, ay2 = int(x2 * scale_x), int(y2 * scale_y)
    hh, ss, vv = h[ay1:ay2, ax1:ax2], s[ay1:ay2, ax1:ax2], v[ay1:ay2, ax1:ax2]
    if hh.size == 0:
        return None
    cyan = int(((hh >= 75) & (hh <= 105) & (ss > 100) & (vv > 120)).sum())
    yellow = int(((hh >= 18) & (hh <= 40) & (ss > 140) & (vv > 140)).sum())
    return cyan, yellow


def evolution_animation_active(frame: np.ndarray | None) -> bool:
    """进化过场动画检测（颜色无关）。

    不同奇波的进化动画颜色各异（实见过满屏深绿、橙红等），不能用固定色相判断。
    共性：整屏被高饱和画面铺满；普通小屋/弹窗界面饱和度均值仅约 25-28，
    而进化动画约 134。故用全屏饱和度均值作为主判据，另保留高饱和橙红占比作为
    兼容特例（某些过场饱和度均值不高但橙红占比极高）。
    """
    if frame is None or frame.ndim != 3 or frame.shape[2] < 3:
        return False
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    # 主判据：颜色无关的满屏高饱和。
    if float(s.mean()) > _EVO_ANIM_SAT_MEAN_MIN:
        return True
    # 兼容特例：高饱和橙红过场占比极高。
    orange = (h >= 3) & (h <= 30) & (s > 120) & (v > 110)
    return float(orange.mean()) > _EVO_ANIM_SAT_MIN


class KiboHutLockTask(BaseGameTask):
    """从当前页扫到第 N 页锁定达标奇波；解锁需双重确认且保护奇特奇波。"""

    ensure_main_on_start = False
    ALLOW_UNLOCK = True  # 允许解锁，但仅在双重确认开启且奇波非奇特时执行。

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = self.tr("奇波管理")
        # 奇波进化动画等待超时后置 True，阻止继续扫描/翻页（审查意见）。
        self._evo_aborted = False
        # 上一次动画等待是否观察到过场/结果页证据；用于区分已证实完成与结果未知。
        self._evo_last_wait: dict[str, bool] | None = None
        # 运行级进化统计：事件发生时立即累加，异常退出也能保留在途请求（审查意见）。
        # 用列表容器便于在 _run_evolve 内重置、在 _evolve_detail 内原地更新。
        self._evo_run_stats: list[EvolveResult] = [EvolveResult(0, 0, 0)]
        # 顶部说明保持一行；详细规则见模块 docstring 与配置项短描述，
        # 避免窄窗口下说明挤占空间或让配置项描述竖排。
        self.description = self.tr(
            "管理奇波专用，不会放生奇波，现有三种工作模式：\n"
            "属性管理：根据自己设置的属性来锁定奇波，奇特奇波会强制上锁\n"
            "筛选清理：专门用于解锁没有闪光的异色/星彩奇波\n"
            "奇波进化：消除红点专用，点击进化当前可进化的奇波"
        )
        self.icon = Icons.Task

        # default_config 的 key 顺序即界面显示顺序：工作模式必须排最前，
        # 由它用 sub_configs 控制下面两组配置互斥显示。
        # 两类解锁开关/风险确认用不同 key，避免两种模式串台。
        self.default_config.update(
            {
                WORK_MODE_KEY: MODE_ATTR,
                **dict.fromkeys(STAT_KEYS, "关闭"),
                "扫描页数": 20,
                NAME_CONFIG_KEY: "",
                NEVER_UNLOCK_KEY: "",
                WEEKLY_BOSS_KEY: False,
                RARE_PRESET_KEY: False,
                "⚠️解锁未达标奇波": False,
                "⚠️我已了解解锁风险": False,
                FILTER_TYPE_KEY: "异色",
                FILTER_NAME_KEY: "",
                FILTER_UNLOCK_KEY: False,
                FILTER_CONFIRM_KEY: False,
                EVOLVE_ENABLE_KEY: False,
                EVOLVE_CONFIRM_KEY: False,
                "_识别等待(秒)": 0.35,
            }
        )
        # sub_configs 两层嵌套（框架递归 AND 判断）：
        #   工作模式 -> 该模式配置项 -> 解锁开关 -> 风险确认。
        # 筛选清理模式没有「扫描页数」：筛选结果靠底部判定自动下滑，无需填页数。
        attr_keys = [
            *STAT_KEYS,
            "扫描页数",
            NAME_CONFIG_KEY,
            NEVER_UNLOCK_KEY,
            WEEKLY_BOSS_KEY,
            RARE_PRESET_KEY,
            "⚠️解锁未达标奇波",
        ]
        clean_keys = [FILTER_TYPE_KEY, FILTER_NAME_KEY, FILTER_UNLOCK_KEY]
        evolve_keys = [EVOLVE_ENABLE_KEY]
        self.config_type.update(
            {
                WORK_MODE_KEY: {
                    "type": "drop_down",
                    "options": list(WORK_MODES),
                    "sub_configs": {
                        MODE_ATTR: attr_keys,
                        MODE_CLEAN: clean_keys,
                        MODE_EVOLVE: evolve_keys,
                    },
                },
                **{key: {"type": "drop_down", "options": list(GRADE_OPTIONS)} for key in STAT_KEYS},
                "扫描页数": {"min": 1, "max": 80, "step": 1},
                "_识别等待(秒)": {"min": 0.1, "max": 2.0, "step": 0.05},
                NAME_CONFIG_KEY: {"type": "line_edit"},
                NEVER_UNLOCK_KEY: {"type": "line_edit"},
                # 双重确认：只有开启了解锁开关，才显示"我已了解风险"确认开关。
                "⚠️解锁未达标奇波": {"sub_configs": {True: ["⚠️我已了解解锁风险"]}},
                FILTER_TYPE_KEY: {"type": "drop_down", "options": list(FILTER_TYPES)},
                FILTER_NAME_KEY: {"type": "line_edit"},
                FILTER_UNLOCK_KEY: {"sub_configs": {True: [FILTER_CONFIRM_KEY]}},
                EVOLVE_ENABLE_KEY: {"sub_configs": {True: [EVOLVE_CONFIRM_KEY]}},
            }
        )
        # 描述保持简短：窄窗口下左侧文字栏会被固定宽度的控件挤窄，长描述会竖排。
        # 详细规则见任务顶部说明，不在配置项描述里展开。
        self.config_description.update(
            {
                WORK_MODE_KEY: self.tr("可根据需求选择不同工作模式。"),
                **{key: self.tr("达到就锁定。") for key in STAT_KEYS},
                "扫描页数": self.tr("从当前页扫到该页，最多 80 页。"),
                "_识别等待(秒)": self.tr("点击后等待详情刷新的秒数。"),
                NAME_CONFIG_KEY: self.tr("名字逗号分隔，扫到即上锁。"),
                NEVER_UNLOCK_KEY: self.tr("永不解锁名单，逗号分隔。"),
                WEEKLY_BOSS_KEY: self.tr("上锁阿玛尔蒂亚、柯瑞夏。"),
                RARE_PRESET_KEY: self.tr("上锁绒心布里尼、星云伊欧。"),
                "⚠️解锁未达标奇波": self.tr("危险：解锁未达标的普通奇波！"),
                "⚠️我已了解解锁风险": self.tr(
                    "二次确认：我已知晓解锁属性未达标的奇波的风险，需同时开启才可正常使用解锁功能"
                ),
                FILTER_TYPE_KEY: self.tr("选择要清理的特殊类型。"),
                FILTER_NAME_KEY: self.tr("名单内奇波强制上锁（即使单独异色/星彩），逗号分隔。"),
                FILTER_UNLOCK_KEY: self.tr("危险：解锁单独异色/星彩，自动上锁闪光！"),
                FILTER_CONFIRM_KEY: self.tr("我已了解此操作会解锁单独异色或星彩奇波，并为闪光和保护名单内的奇波上锁。"),
                EVOLVE_ENABLE_KEY: self.tr("危险：点击所有可进化奇波并点击进化，进化不可逆。"),
                EVOLVE_CONFIRM_KEY: self.tr(
                    "我已知晓进化可能会导致想要培养的奇波提前进化，进化不可逆，需同时开启才可正常使用"
                ),
            }
        )

    def _box(self, coords: tuple[int, int, int, int]):
        x1, y1, x2, y2 = coords
        return self.box_of_screen(x1 / 800, y1 / 450, x2 / 800, y2 / 450)

    def _ocr_match(self, key: str):
        """画面 OCR 匹配规则：优先取 assets/lang 五语言，缺失时回退简中常量。

        审查意见(P2)：筛选/进化依赖的画面文字不能硬编码简中，切游戏语言后会
        找不到按钮/弹窗。UI 提示仍用 self.tr()，这里只管画面识别。
        """
        lang_key = _OCR_LANG_KEYS.get(key)
        if lang_key:
            try:
                matches = self.lang.kibo_hut.matchers_for_all_locales(lang_key)
                if matches:
                    return matches
            except Exception:
                pass
        return _TEXT_PATTERNS.get(key)

    def _ocr_lang_texts(self, lang_key: str) -> list[str]:
        """取某条目的所有语言纯文本（用于 `in` 子串判断），含简中兜底。"""
        texts: list[str] = []
        try:
            for value in self.lang.kibo_hut.matchers_for_all_locales(lang_key):
                if isinstance(value, str) and value:
                    texts.append(value)
        except Exception:
            pass
        return texts

    def _read_grade_info(self, frame) -> tuple[dict[str, str] | None, dict[str, tuple[str, str]]]:
        """一次 OCR 同时产出等级与原始文本，避免对同一帧重复识别六维。

        旧代码先用 ``_read_grades`` 读等级、再用 ``_read_grade_details`` 读原始
        文本，同一帧的六个框被 OCR 两遍（每只奇波至少 12 次识别），是"重复扫
        六维、耗时久"的直接原因。
        """
        grades: dict[str, str] = {}
        details: dict[str, tuple[str, str]] = {}
        scale = frame.shape[1] / 800
        for stat, coords in _GRADE_BOXES.items():
            box = self._box(coords)
            boxes = self.ocr(box=box, frame=frame, det=False)
            text = "".join(item.name for item in boxes)
            grade, raw = grade_from_pixels(text, box.crop_frame(frame), scale)
            if grade:
                grades[stat] = grade
                details[stat] = (grade, raw)
        if len(grades) != len(STAT_KEYS):
            return None, details
        return grades, details

    def _read_grades(self, frame) -> dict[str, str] | None:
        """只取等级字典，供启动检测等场景使用。"""
        grades, _details = self._read_grade_info(frame)
        return grades

    def _page_text(self, frame) -> str:
        """读取标题行文本。det=False（单行）避免把锁定图标单独识别成数字。"""
        boxes = self.ocr(box=self._box(_PAGE_BOX), frame=frame, det=False)
        return "".join(box.name for box in boxes)

    def _read_page(self, frame) -> int | None:
        return parse_page(self._page_text(frame))

    def _read_name(self, frame) -> str:
        """读取详情面板顶部的奇波名字（det=False 单行识别）。"""
        boxes = self.ocr(box=self._box(_NAME_BOX), frame=frame, det=False)
        return "".join(box.name for box in boxes)

    def _is_in_hut(self, frame) -> bool:
        """左下角能读到页码即视为已进入奇波小屋（主界面该处 OCR 非数字）。"""
        if frame is None or self.is_loading_screen(frame):
            return False
        return self._read_page(frame) is not None

    def _hut_entry_visible(self, frame) -> bool:
        """当前帧右上角入口图标区域确实有画面内容（不是空帧/纯色/黑屏）。

        审查意见(P2)：入口按键前必须用当前帧确认"主界面 + 入口来源"仍在。
        这里只判断局部灰度极差，不做截图模板匹配；裁剪无效时视为无证据。
        """
        if frame is None or self.is_loading_screen(frame):
            return False
        try:
            crop = self._box(_HUT_ICON_BOX).crop_frame(frame)
        except Exception:
            return False
        if crop is None or crop.size == 0:
            return False
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        return int(gray.max()) - int(gray.min()) >= 20

    def _try_enter_hut(self) -> bool:
        """若尚未进入奇波小屋，先按 P，失败则按住 Alt 点击右上角图标。

        返回切换后是否已处于小屋界面。P 是默认快捷键；玩家改键后会失效，此时
        用 Alt + 鼠标点击图标（不依赖时有时无的红点）作为兜底入口。

        审查意见(P2)：整个入口流程只在**一个** self.loop 内完成。每次输入前
        都用当前帧重新核验：不是加载/空帧、仍未在小屋、入口图标区域仍可见。
        输入后不另起独立轮询，继续在同一 loop 里取新帧判定；这样中途画面
        消失或来源变化时不会继续盲按 P / Alt / 点击。
        """
        # 启动瞬间游戏窗口可能尚未恢复可见（ok-ap 重新激活窗口约需 2 秒），
        # 此时取到的帧读不到页码。若据短窗口的"读不到"就判定不在小屋并按 P，
        # 在已打开的小屋界面按 P（toggle）反而会把它关掉。故初始确认给足时间，
        # 只有当较长时间内始终读不到页码，才认为确实不在小屋。
        stage = "probe"
        saw_valid_frame = False
        alt_down = False
        for frame in self.loop(14, raise_if_time_out=False):
            if frame is None or self.is_loading_screen(frame):
                continue
            saw_valid_frame = True
            if self._is_in_hut(frame):
                if alt_down:
                    self.send_key_up("alt")
                self.log_info(self.tr("已在奇波小屋界面。") if stage == "probe" else self.tr("已进入奇波小屋。"))
                return True
            if not self._hut_entry_visible(frame):
                continue
            if stage == "probe":
                self.log_info(self.tr("未在小屋界面，尝试按 P 进入。"))
                self.send_key("p", down_time=0.09)
                stage = "after_p"
                continue
            if stage == "after_p":
                # 改键兜底：按住 Alt 释放光标，点击右上角兔子图标。
                # Alt 按下被拒绝时不点击；按下成功后无论后续如何都要松键。
                self.log_info(self.tr("按 P 未进入，尝试按住 Alt 点击右上角奇波小屋图标。"))
                if self.send_key_down("alt") is False:
                    self.log_info(self.tr("Alt 按下被拒绝，跳过图标点击。"))
                    stage = "done"
                    continue
                alt_down = True
                try:
                    self.sleep(0.2)
                    x, y = _HUT_ICON_CLICK
                    self.click_relative(x / 800, y / 450)
                except Exception as exc:  # 点击失败不应让整个任务崩溃，交给下面的确认流程处理。
                    self.log_info(self.tr("点击图标失败：{error}").format(error=exc))
                stage = "after_alt"
                continue
            # after_alt / done：只继续取帧判定是否进屋，不再发送输入。
        if alt_down:
            self.send_key_up("alt")
        if not saw_valid_frame:
            self.log_info(self.tr("未取得有效游戏画面，跳过进入小屋的输入。"))
        return False

    def _is_locked(self, frame) -> bool:
        return locked_from_pixels(self._box(_LOCK_BOX).crop_frame(frame))

    def _set_locked(self, frame, target: bool, guard=None) -> bool:
        """切换锁定状态。``guard`` 为可选的「写入前复核」守卫。

        审查意见（TOCTOU）：解锁决策基于点击后读到的帧，但旧实现写入前又另取一帧，
        只检查当前锁态，不复核保护条件。若详情跨过固定等待切到了受保护奇波，解锁
        就会作用到错误对象。传入 guard 时，它在新帧上复核全部保护条件，并返回
        **最终核验的那张帧**（None/False 表示放弃）；写入前用该帧再判一次锁态，
        确保判定、核验、写入三者指向同一只且锁态一致。
        """
        # 审查意见(P1)：写入必须发生在**同一张有效新帧**上。上锁/解锁两条路径
        # 都不能沿用旧帧——旧帧可能是上一只奇波，跨帧点击会反向切换或误解锁。
        # 取不到有效新帧一律放弃，绝不盲点。
        fresh = self.next_frame()
        if fresh is None or self.is_loading_screen(fresh):
            self.log_info(f"写入前未取得有效新帧，放弃切换锁态（目标={target}）。")
            return False
        frame = fresh
        if self._is_locked(frame) == target:
            return False
        if not target and not self.ALLOW_UNLOCK:
            return False
        # 写入前复核：守卫在有效新帧上重新核验全部保护条件，返回该最终核验帧。
        # 审查意见：锁态必须在守卫最终核验的那张帧上判断，而非进入时的旧帧——
        # 否则旧帧显示"已锁"、守卫新帧已切到"未锁且允许解锁"的其它奇波时，会误点。
        # 守卫返回 None/False 表示放弃；返回帧时用该帧判锁态，目标已处于 desired
        # 态就跳过点击，仅仍为待切换态才点击。
        if guard is not None:
            guard_frame = guard(frame)
            if guard_frame is None or guard_frame is False:
                return False
            # 兼容返回 True 的旧守卫（无帧信息）：沿用进入时的帧，不额外复判。
            # 新版守卫返回最终核验帧时，必须在该帧上复判锁态：目标已处于 desired
            # 态就跳过点击，确保"核验帧 = 写入帧"，避免跨帧误点另一只奇波。
            if guard_frame is not True and self._is_locked(guard_frame) == target:
                return False
        x, y = _LOCK_CLICK
        if self.click_relative(x / 800, y / 450) is False:
            return False
        for refreshed in self.loop(4, raise_if_time_out=False):
            if refreshed is None or self.is_loading_screen(refreshed):
                continue
            if self._is_locked(refreshed) == target:
                return True
        return False

    def _wait_detail(self, timeout: float):
        """取一帧读出一次六维，返回 ``(frame, grades, details)``。

        旧实现用"六维与上一只不同"作为刷新完成的信号：相邻两只六维恰好相同
        时永远等不到，会空等 3 秒超时、再点一次又等 3 秒，最后静默跳过整只
        奇波（日志里那只奇波完全消失）。现在点击后固定等待 ``settle`` 秒即
        读取一次，不再依赖六维内容比较。

        六维读取失败时仍返回 ``(frame, None, details)``，保留帧供调用方执行
        名字/奇特保护（审查意见：这些规则独立于六维，不能因六维读不到而漏锁）。
        只有连有效帧都取不到才返回 None。
        """
        for frame in self.loop(timeout, raise_if_time_out=False):
            if frame is None or self.is_loading_screen(frame):
                continue
            grades, details = self._read_grade_info(frame)
            return frame, grades, details
        return None

    def _unlock_guard(
        self,
        column: float,
        row: float,
        requirement: dict[str, str],
        name_targets: list[str],
        never_unlock_targets: list[str],
        settle: float,
        badge_y: float | None = None,
    ) -> bool:
        """写入前在**同一张有效新帧**上复核属性模式的全部解锁保护条件（审查意见 P1）。

        判定帧与写入帧之间详情可能切到另一只奇波，故绝不能把"判定帧的名字"和
        "写入帧的六维/锁态"混用。这里每轮取一张新帧，在该帧上一次性读齐：
        卡片选中态、奇特标记、六维、名字。任一判据读不到或不满足即放弃；
        名字归一化后为空（读失败）时换一帧重新读齐全部判据。
        只有所有判据在同一帧同时满足，才允许解锁。
        """
        protected = (never_unlock_targets or []) + (name_targets or [])
        for _ in range(3):
            frame = self.next_frame()
            if frame is None or self.is_loading_screen(frame):
                self.sleep(settle)
                continue
            # 1) 卡片仍是本格选中态（避免详情延迟刷新导致判定对象已切换）。
            if not self._card_selected(frame, column, row, badge_y):
                self.sleep(settle)
                continue
            # 2) 奇特奇波：一律不解锁。
            if self._is_rare(frame):
                self.log_info(f"奇波[{column},{row}] 写入前复核为奇特奇波，放弃解锁。")
                return False
            # 3) 六维：读不到或仍达标都不能确认"该解锁"，保守放弃。
            grades, _ = self._read_grade_info(frame)
            if grades is None or matches_requirement(grades, requirement):
                self.log_info(f"奇波[{column},{row}] 写入前复核六维不符或读取失败，放弃解锁。")
                return False
            # 4) 名字：两个名单都核对；归一化后为空视为读取失败，换帧重算全部判据。
            if name_targets or never_unlock_targets:
                name = self._read_name(frame)
                if not normalize_name(name):
                    self.log_info(f"奇波[{column},{row}] 写入前复核名字读取失败，换帧重算。")
                    self.sleep(settle)
                    continue
                if name_matches(name, protected):
                    self.log_info(f"奇波[{column},{row}] 写入前复核命中保护名单，放弃解锁。")
                    return False
            # 返回最终核验帧：_set_locked 将在同一帧上复判锁态，避免跨帧误点。
            return frame
        self.log_info(f"奇波[{column},{row}] 写入前多次复核均未取得一致帧，放弃解锁。")
        return False

    def _clean_unlock_guard(
        self,
        column: float,
        click_y: float,
        badge_y: float,
        protected_names: list[str],
        settle: float,
    ) -> bool:
        """清理模式解锁前，在**同一张有效新帧**上复核全部保护条件（审查意见 P1）。

        详情延迟刷新时判定帧可能是「单独异色甲」，而写入帧已切到「闪光异色乙」
        或保护名单个体；旧代码无守卫、只在新帧看锁态，会误解锁。这里每轮取一张
        新帧，在该帧上一次性读齐：筛选仍生效、卡片选中态、闪光判定、名字保护。
        只有明确「筛选生效 + 卡片选中 + 非闪光 + 名字未命中」才允许解锁；
        空帧/加载/证据不足一律换帧重试或放弃，绝不切换错误对象的锁态。
        """
        for _ in range(3):
            frame = self.next_frame()
            if frame is None or self.is_loading_screen(frame):
                self.sleep(settle)
                continue
            # 1) 筛选仍生效（避免面板被关闭/切换后继续按旧条件解锁）。
            # 审查意见(P1)：传入当前 frame，在同一帧核对筛选/卡片/闪光/名单/锁态；
            # 任一条件需要重试时换帧重算全部判据，绝不混用不同帧的证据。
            if not self._filter_active(frame):
                self.sleep(settle)
                continue
            # 2) 卡片仍是本格选中态。
            if not self._card_selected(frame, column, click_y, badge_y):
                self.sleep(settle)
                continue
            # 3) 闪光：只有明确「非闪光」才解锁；闪光或识别不确定都不解锁。
            flash = self._is_flash(frame)
            if flash is not False:
                self.log_info(f"奇波[{column},{badge_y}] 写入前复核闪光不确定/为闪光，放弃解锁。")
                return False
            # 4) 名字保护：读了名单就必须成功读到名字且未命中；读失败换帧重算。
            if protected_names:
                name = self._read_detail_name(frame)
                if not normalize_name(name):
                    self.log_info(f"奇波[{column},{badge_y}] 写入前复核名字读取失败，换帧重算。")
                    self.sleep(settle)
                    continue
                if name_matches(name, protected_names):
                    self.log_info(f"奇波[{column},{badge_y}] 写入前复核命中名字保护名单，放弃解锁。")
                    return False
            # 返回最终核验帧：_set_locked 将在同一帧上复判锁态，避免跨帧误点。
            return frame
        self.log_info(f"奇波[{column},{badge_y}] 写入前多次复核均未取得一致帧，放弃解锁。")
        return False

    def _is_rare(self, frame) -> bool:
        """详情面板顶部图标行是否有奇特图标（异色/闪光/星彩任一）。"""
        return is_rare_from_pixels(self._box(_RARE_ICON_BOX).crop_frame(frame))

    def _read_name_with_retry(self, frame, settle: float, attempts: int = 3) -> tuple[str, bool]:
        """读名字并有界重试，区分「读取失败」与「成功读取但未命中」。

        审查意见：配置名字后，OCR 偶发失败会得到空串；空串不能当成「未命中保护名单」
        而继续解锁，否则保护名单里的奇波会被误解锁。这里重试若干次取新帧，仍读不到
        则返回 ``(名字, False)`` 表示读取失败，调用方必须据此跳过解锁。
        """
        name = self._read_name(frame)
        for _ in range(max(0, attempts - 1)):
            if name:
                break
            self.sleep(settle)
            fresh = self.next_frame()
            if fresh is None or self.is_loading_screen(fresh):
                continue
            name = self._read_name(fresh)
        return name, bool(name)

    def _scan_slot(
        self,
        column: int,
        row: int,
        requirement: dict[str, str],
        settle: float,
        unlock_enabled: bool = False,
        name_targets: list[str] | None = None,
        never_unlock_targets: list[str] | None = None,
    ) -> str:
        x, y = column / 800, row / 450
        if self.click_relative(x, y) is False:
            return SLOT_UNCHANGED
        self.sleep(settle)
        result = self._wait_detail(0.5)
        if result is None:
            # 详情可能尚未刷新完，至多重试一次点击+读取，不再空等数秒。
            if self.click_relative(x, y) is False:
                return SLOT_UNCHANGED
            self.sleep(settle)
            result = self._wait_detail(0.5)
        if result is None:
            # 连帧都取不到：无从执行任何规则，记日志避免静默跳过。
            self.log_info(f"奇波[{column},{row}] 详情读取失败，跳过。")
            return SLOT_UNCHANGED
        frame, grades, details = result
        raw_text = " ".join(f"{stat}={grade}<{raw}>" for stat, (grade, raw) in details.items())
        rare = self._is_rare(frame)

        # 名字与奇特保护独立于六维：先执行，读取失败不得阻断这两条规则。
        # 审查意见：只配名字时，若六维两次读取失败就提前返回，名字清晰的目标
        # 和需强制保护的奇特奇波都会漏锁。
        name, name_ok = ("", True)
        if name_targets or never_unlock_targets:
            name, name_ok = self._read_name_with_retry(frame, settle)
        name_hit = name_matches(name, name_targets) if name_targets else False
        never_unlock_hit = name_matches(name, never_unlock_targets) if never_unlock_targets else False
        self.log_info(
            f"奇波[{column},{row}] {raw_text} 奇特={rare} 名字={name!r} "
            f"名字读取成功={name_ok} 名字命中={name_hit} 永不解锁命中={never_unlock_hit}"
        )

        # 名字命中优先：不论属性是否达标都上锁；已是锁定态则保持（_set_locked 会跳过）。
        # 名字命中的奇波永不进入解锁分支，即使是普通奇波、即使开启了解锁选项。
        if name_hit:
            self.log_info(f"奇波[{column},{row}] 名字命中，上锁并保持。")
            return slot_action(self._set_locked(frame, True), SLOT_LOCKED)
        # 奇特奇波防呆：单独闪光/单独异色/闪光星彩/闪光异色等全部组合，
        # 无论属性是否达标都强制上锁。不依赖六维，六维读不到也照样保护。
        if rare:
            if grades is not None and not matches_requirement(grades, requirement):
                self.log_info(f"奇波[{column},{row}] 奇特奇波未达标，防呆上锁。")
            return slot_action(self._set_locked(frame, True), SLOT_LOCKED)

        # 属性判定才需要六维成功；读不到只跳过属性比较，不阻断上面的保护规则。
        if grades is None:
            self.log_info(f"奇波[{column},{row}] 六维读取失败，跳过属性判定（不解锁）。")
            return SLOT_UNCHANGED
        hit = matches_requirement(grades, requirement)
        self.log_info(f"奇波[{column},{row}] 判定等级={grades} 命中={hit} 奇特={rare} 名字命中={name_hit}")

        # 普通奇波：达标即锁定；未达标且已双重确认则解锁。
        if hit:
            return slot_action(self._set_locked(frame, True), SLOT_LOCKED)
        if unlock_enabled:
            # 解锁保护规则：配置名字/永不解锁名单后必须「成功读到名字且均未命中」
            # 才允许解锁。名字读取失败（name_ok=False）不能当成未命中——那正是
            # 保护名单里奇波被误解锁的路径（审查意见）。有界重试仍失败则跳过解锁。
            if (name_targets or never_unlock_targets) and not name_ok:
                self.log_info(f"奇波[{column},{row}] 名字读取失败，禁止解锁（避免误解锁保护名单/永不解锁名单）。")
                return SLOT_UNCHANGED
            # 画面只能看到当前锁定状态，无法区分锁定来源；「永不解锁名单」是
            # 用户显式提供的可验证保护规则：命中就保持原状，绝不调用解锁。
            if never_unlock_hit:
                self.log_info(f"奇波[{column},{row}] 在永不解锁名单，保持当前锁定状态。")
                return SLOT_UNCHANGED

            # 审查意见（TOCTOU/P1）：写入前在同一张新帧上复核全部保护条件，
            # 绝不把判定帧的名字与写入帧的六维/锁态混用。名字读取失败换帧时
            # 所有判据一起重算；任一不符即放弃解锁。
            def unlock_guard(_write_frame) -> bool:
                return self._unlock_guard(
                    column, row, requirement, name_targets or [], never_unlock_targets or [], settle
                )

            self.log_info(f"奇波[{column},{row}] 未达标且非奇特，执行解锁（写入前同帧复核）。")
            return slot_action(self._set_locked(frame, False, guard=unlock_guard), SLOT_UNLOCKED)
        return SLOT_UNCHANGED

    def _goto_next_page(self, target: int) -> bool:
        """按 D 翻到下一页，等待页码真正变成 target 才返回 True。

        旧逻辑每 0.8 秒盲按一次、连按 12 秒，页码识别错误时会一直翻到报错。
        现在每次按键后都等待观测页码：到位即返回；若页码变化但不是目标页，
        以实际页码为准回报 False；若完全没变化才补按一次，最多按两次。
        """
        before = self._read_page(self.next_frame())
        presses = 0
        next_press = self.active_time()  # 首次立即按；之后每次按键间隔 2.5 秒。
        for frame in self.loop(7, raise_if_time_out=False):
            if frame is None or self.is_loading_screen(frame):
                continue
            page = self._read_page(frame)
            if page is None:
                continue
            if page == target:
                return True
            if page != before:
                # 页码已经变了却不是目标：翻过头或起始页识别有偏差，交回 run() 处理。
                return False
            if presses < 2 and self.active_time() >= next_press:
                self.send_key("d", down_time=0.09)
                presses += 1
                next_press = self.active_time() + 2.5
        return False

    # ── 筛选清理模式：通过游戏内筛选面板，解锁单独异色/星彩，保留闪光 ──
    def _is_flash(self, frame) -> bool | None:
        """首位图标：True=闪光，False=确认无闪光，None=识别不确定。"""
        return flash_state_from_pixels(self._box(_FLASH_BOX).crop_frame(frame))

    def _ocr_click(self, key: str, frame) -> bool:
        """在当前帧的右侧面板内 OCR 查找按钮文字并点击其中心。

        审查意见(P1)：click() 返回 False 表示点击被输入层拒绝，不能当作成功，
        否则调用方会误以为按钮已点击而继续后续（可能解锁）流程。
        """
        boxes = self.ocr(
            box=self._box(_PANEL_BOX),
            frame=frame,
            match=self._ocr_match(key),
            det=True,
        )
        return bool(boxes and self.click(boxes[0]) is not False)

    def _find_and_click(self, key: str, scroll_dir: int, max_scroll: int) -> bool:
        """滚动面板直到 OCR 找到目标按钮并点击。scroll_dir>0 向上，<0 向下。"""
        for step in range(max_scroll + 1):
            frame = self.next_frame()
            if frame is None or self.is_loading_screen(frame):
                continue
            if self._ocr_click(key, frame):
                self.log_info(self.tr("筛选面板已点击「{key}」。").format(key=key))
                return True
            if step < max_scroll:
                sx, sy = _PANEL_SCROLL
                self.scroll_relative(sx / 800, sy / 450, scroll_dir)
                self.sleep(0.4)
        self.log_info(self.tr("筛选面板未找到「{key}」。").format(key=key))
        return False

    def _all_huts_selected(self, frame) -> bool:
        """回读「所有小屋」按钮是否为选中态（深色星空底），纯画面判据。

        审查意见：click() 返回成功只代表指令发出，不能证明筛选范围真的切到
        「所有小屋」。实机截图（当前小屋选中 / 所有小屋选中两张）实测：选中的
        「所有小屋」深色占比≈0.82，未选中白底≈0.015；「当前小屋」反之。判据与
        类型按钮一致，复用 filter_type_selected_from_pixels。OCR 漏检 / 裁剪无效
        一律视为「无证据」，返回 False 让调用方重试，绝不猜测为已选中。
        """
        pattern = self._ocr_match("所有小屋")
        if pattern is None:
            return False
        boxes = self.ocr(box=self._box(_PANEL_BOX), frame=frame, match=pattern, det=True)
        if not boxes:
            return False
        return any(
            filter_type_selected_from_pixels(p)
            for p in (self._type_button_pixels(frame, box) for box in boxes)
            if p is not None
        )

    def _open_filter(self) -> bool:
        x, y = _FUNNEL_CLICK
        if self.click_relative(x / 800, y / 450) is False:
            return False
        self.sleep(0.6)
        # 面板滚动位置不固定：本次打开时筛选范围「所有小屋」可能被滚出视野
        # （实测第二次筛选后，面板停在「奇波资质/特殊奇波类型」那屏）。
        # 识别不到就一直向上滑面板，直到看见「所有小屋」并点击它。
        if not self._find_and_click("所有小屋", scroll_dir=3, max_scroll=12):
            return False
        # 审查意见：点完必须回读确认「所有小屋」真的选中，不能只信 click()。
        # 回读失败（点偏/动画延迟/按钮滚出视野）则向上滑再点再读，重试 N 次；
        # 全部失败放弃清理，避免按错误范围（当前小屋）解锁其它小屋的奇波。
        verified = False
        for retry in range(_ALL_HUTS_RETRY):
            frame = self.next_frame()
            if frame is None or self.is_loading_screen(frame):
                self.sleep(0.3)
                continue
            if self._all_huts_selected(frame):
                verified = True
                break
            # 未选中：按钮可能滚出视野或首次点击没生效，向上滑再点再读。
            if retry < _ALL_HUTS_RETRY - 1:
                if not self._find_and_click("所有小屋", scroll_dir=3, max_scroll=4):
                    break
                self.sleep(0.3)
        if not verified:
            self.log_info(self.tr("回读「所有小屋」选中态失败，放弃筛选清理以避免误解锁。"))
            return False
        return True

    def _filter_active(self, frame=None) -> bool:
        """左下角是否显示「奇波筛选中」，确认筛选已生效。

        审查意见(P1)：写入前守卫必须能传入自己正在核验的那张帧，让「筛选生效」
        与「卡片选中/闪光/名字/锁态」判定落在同一帧。传入 frame 时只查该帧，
        不再另取新帧——否则详情在换帧间刷新，会把上一只的决定用到当前对象。
        未传 frame（如确认筛选后的一次性检查）时保留有界换帧重试。
        """
        if frame is not None:
            if frame is None or self.is_loading_screen(frame):
                return False
            boxes = self.ocr(
                box=self._box((30, 400, 140, 432)),
                frame=frame,
                match=self._ocr_match("筛选中"),
                det=True,
            )
            return bool(boxes)
        for _ in range(5):
            frame = self.next_frame()
            if frame is None:
                continue
            boxes = self.ocr(
                box=self._box((30, 400, 140, 432)),
                frame=frame,
                match=self._ocr_match("筛选中"),
                det=True,
            )
            if boxes:
                return True
            self.sleep(0.3)
        return False

    def _type_button_pixels(self, frame, box):
        """裁剪类型按钮 OCR box 并向四周扩展，覆盖按钮深色背景带。

        返回 ``None`` 表示裁剪越界/空图。OCR box 是实际帧像素坐标，pad 需按
        基准 800 宽换算到实际帧宽，保证 1920x1080 下扩展量一致。
        """
        if frame is None:
            return None
        pad = max(2, round(_FILTER_BTN_PAD * frame.shape[1] / 800))
        x1 = max(0, box.x - pad)
        y1 = max(0, box.y - pad)
        x2 = min(frame.shape[1], box.x + box.width + pad)
        y2 = min(frame.shape[0], box.y + box.height + pad)
        if x2 <= x1 or y2 <= y1:
            return None
        return frame[y1:y2, x1:x2]

    def _filter_scope_ok(self, type_name: str) -> bool:
        """点「确认」前核对筛选面板内：目标类型按钮选中，其它类型按钮未选中。

        审查意见 + 实机证据修正：
        - 旧实现在确认后读左下角状态区的类型文字，但实机截图
          （dev_frames/st_filter_confirmed.png）显示那里只有「奇波筛选中」，
          没有「异色/星彩」文字，导致清理模式完全失效（审查的 Unverified finding 坐实）。
        - 面板内「特殊奇波类型」行的按钮：选中的是深色高亮（实测灰度<110 占比
          ≈0.275），未选中的是白底（≈0.000）。据此验证"本轮确实选中了目标类型"
          （来自本轮确认），且其它类型未选中（唯一生效类型，排除旧条件残留）。
        - 必须在点「确认」前、面板仍打开时调用；证据不足一律返回 False 跳过，
          绝不放行解锁。
        """
        pattern = self._ocr_match(type_name)
        if pattern is None:
            return False
        for _ in range(5):
            frame = self.next_frame()
            if frame is None or self.is_loading_screen(frame):
                self.sleep(0.3)
                continue
            # 目标类型按钮：OCR 找到文字框，扩展裁剪后判深色选中态。
            target_boxes = self.ocr(box=self._box(_PANEL_BOX), frame=frame, match=pattern, det=True)
            if not target_boxes:
                self.sleep(0.3)
                continue
            target_selected = any(
                filter_type_selected_from_pixels(self._type_button_pixels(frame, box)) for box in target_boxes
            )
            if not target_selected:
                self.sleep(0.3)
                continue
            # 其它类型按钮必须都未选中，确保唯一生效类型（排除旧条件残留）。
            # 类型行固定三个按钮：异色/星彩/闪光；清理只用异色或星彩。
            # 审查意见：OCR 空列表 / 裁剪无效都不能当成"未选中"——那是"没证据"，
            # 不是"证据表明未选中"。每个其它类型都必须拿到至少一个有效裁剪并
            # 确认未选中；任一类型无有效证据或判为选中，本轮就不放行，重试。
            others_ok = True
            for other in _FILTER_TYPE_BUTTONS:
                if other == type_name:
                    continue
                other_pattern = self._ocr_match(other)
                if other_pattern is None:
                    others_ok = False
                    break
                other_boxes = self.ocr(box=self._box(_PANEL_BOX), frame=frame, match=other_pattern, det=True)
                if not other_boxes:
                    others_ok = False
                    break
                # 只有裁剪有效（非 None）的框才是有效证据；在这些框里判断选中态。
                valid_pixels = [
                    p for p in (self._type_button_pixels(frame, box) for box in other_boxes) if p is not None
                ]
                if not valid_pixels:
                    others_ok = False
                    break
                if any(filter_type_selected_from_pixels(p) for p in valid_pixels):
                    others_ok = False
                    break
            if others_ok:
                return True
            self.sleep(0.3)
        return False

    def _close_filter(self) -> None:
        x, y = _BACK_CLICK
        self.click_relative(x / 800, y / 450)
        self.sleep(0.4)

    def _grid_frame(self, frame=None):
        """取网格 ROI 帧。frame=None 时自行取一帧。"""
        if frame is None:
            frame = self.next_frame()
        if frame is None:
            return None
        return self._box(_GRID_ROI).crop_frame(frame).copy()

    def _wait_grid_settled(self, timeout: float = 2.0) -> None:
        """等待滚动动画停稳，避免动画中途点击固定坐标而点到空格。"""
        prev = None
        for frame in self.loop(timeout, raise_if_time_out=False):
            if frame is None or self.is_loading_screen(frame):
                continue
            cur = self._grid_frame(frame)
            if grid_settled(prev, cur):
                return
            prev = cur

    def _read_detail_name(self, frame) -> str:
        """读详情栏名字；失败返回空串。仅用于保护名单核对与日志，不用于选择判定。"""
        if frame is None:
            return ""
        try:
            return self._read_name(frame)
        except Exception:
            return ""

    def _read_detail_name_with_retry(self, frame, settle: float, attempts: int = 3) -> tuple[str, bool]:
        """清理模式：有界重试读名字，返回 ``(名字, 是否成功)``。

        审查意见：配置保护名单后，OCR 失败得到的空串不能当成「未命中名单」
        而对单独异色/星彩执行解锁——那会解除保护名单里奇波的锁定。重试仍失败
        时返回 ok=False，调用方必须跳过解锁。
        """
        name = self._read_detail_name(frame)
        for _ in range(max(0, attempts - 1)):
            if name:
                break
            self.sleep(settle)
            fresh = self.next_frame()
            if fresh is None or self.is_loading_screen(fresh):
                continue
            name = self._read_detail_name(fresh)
        return name, bool(name)

    def _card_selected(self, frame, column: float, row: float, badge_y: float | None = None) -> bool:
        """判断指定卡片是否出现选中高亮（实时帧，不依赖详情名字）。"""
        by = badge_y if badge_y is not None else row + _BADGE_CLICK_UP
        x1, x2 = column - _SELECT_CARD_HALF_W, column + _SELECT_CARD_HALF_W
        y1, y2 = by - _SELECT_CARD_TOP, by - _SELECT_CARD_BOTTOM
        # 先把 ROI 钳制在 800x450 基准画面内。数字牌中心允许 y=40-49，
        # badge_y=46 时 y1=-4；ok-script 的 crop_frame 会原样把负坐标换算成
        # 负切片（1920x1080 下 -10:98），得到空图后 OpenCV 断言会中止整个扫描。
        # 审查意见：先限制裁剪边界，再检查裁剪结果是否为空。
        x1, x2 = max(0.0, min(800.0, x1)), max(0.0, min(800.0, x2))
        y1, y2 = max(0.0, min(450.0, y1)), max(0.0, min(450.0, y2))
        if x2 <= x1 or y2 <= y1 or frame is None:
            return False
        # _box 的基准坐标是整数像素；数字牌中心经 DFT 子像素拟合后带小数，
        # 这里取整以免 ty 报 float/int 不匹配（对像素 ROI 无精度损失）。
        pixels = self._box((int(x1), int(y1), int(x2), int(y2))).crop_frame(frame)
        if pixels is None or getattr(pixels, "size", 0) == 0:
            return False
        return selected_card_from_pixels(pixels)

    def _click_slot_until_selected(
        self,
        column: float,
        row: float,
        settle: float,
        badge_y: float | None = None,
    ) -> tuple[bool, np.ndarray | None]:
        """点击一格并确认该卡片变为选中态；点空气则在格内上下偏移重试。

        返回 ``(是否选中成功, 选中后的帧)``。滚动后格子位置会整体偏移，固定行
        坐标可能落在等级牌缝隙，点下去不会选中任何卡片（旧实现据此对上一只
        重复操作）。这里以「卡片高亮选中态」为准，完全不看详情名字：同种奇波
        名字相同，相邻两只点击成功后名字不变，旧逻辑会误判点空气并反复偏移
        （审查意见）。名字只用于保护名单核对与日志，不再用于选择判定/去重。
        """
        # 候选 y：点击点及上下偏移（基准像素），覆盖立绘主体与数字牌。
        # 矮奇波立绘很小，数字牌紧邻其下方，因此向上偏移更可能命中卡片。
        offsets = (0, +6, -6, +12, -12, +18, -18, +24)
        for dy in offsets:
            x, y = column / 800, (row + dy) / 450
            if self.click_relative(x, y) is False:
                continue
            self.sleep(settle)
            frame = self.next_frame()
            if frame is None or self.is_loading_screen(frame):
                continue
            if self._card_selected(frame, column, row, badge_y):
                return True, frame
            # 审查意见(P1)：偏移重试前用新帧确认页面/目标来源仍在。
            # 数字牌从当前帧消失（页面切换或筛选被关）时，后续偏移全是空点，
            # 丢弃本屏坐标直接放弃，避免对已不存在的目标反复点击。
            centers = detect_badge_centers(frame)
            if (
                badge_y is not None
                and centers
                and not any(
                    abs(cx - column) < _BADGE_CELL_RIGHT and abs(cy - badge_y) < _BADGE_ROW_SPACING / 2
                    for cx, cy in centers
                )
            ):
                self.log_info(f"数字牌[{column},{badge_y}] 来源已消失，停止偏移重试。")
                return False, None
        return False, None

    def _scan_clean_screen(
        self,
        settle: float,
        scan_rows: int | None = None,
        stats: dict | None = None,
        protected_names: list[str] | None = None,
    ) -> int:
        """扫描当前可见网格：从实时帧检测数字牌 -> 点中卡片 -> 处理锁定。

        点击目标完全来自 ``detect_badge_centers`` 检测到的数字牌中心，而不是固定
        行坐标。这样下滑后网格整体平移、或最底行奇波较矮时，都能命中真实奇波；
        检测结果里没有的位置一律不点，避免"点空气"。每个位置点击后用「卡片高亮
        选中态」确认，失败时在该卡片的立绘/数字牌附近微调重试。

        不再按名字去重：两个不同个体可以都叫「异色菇噜噜」，同名个体之间即使
        隔着其他奇波，旧 ``seen`` 也会跳过后一个个体（含保护名单中尚未上锁者）。
        跨屏重复出现的个体由 ``_set_locked`` 的目标状态判等——已是目标态就不会
        点击，因此无需按名字跳过（审查意见）。名字只用于保护名单核对与日志。

        ``scan_rows`` 为要扫描的最下面几行（None=全扫）。奇波从底部进入视野，
        每屏只扫最下 ``scan_rows`` 行即可覆盖新露出的行，避免每屏从头重扫。

        ``protected_names`` 为名字保护名单：命中的奇波强制上锁（即使原本解锁、
        即使是单独异色/星彩）。

        ``stats`` 若传入，回填 ``detected``（本屏检测到的数字牌总数）与
        ``clicked``（本屏实际点中的卡片数），供调用方判断本屏是否"找到奇波"。
        """
        changed = 0
        screen = self.next_frame()
        if screen is None or self.is_loading_screen(screen):
            if stats is not None:
                stats.update(detected=0, clicked=0)
            return 0
        centers = detect_badge_centers(screen)
        to_click = bottom_row_centers(centers, scan_rows)
        self.log_info(
            self.tr("本屏检测到 {count} 个奇波数字牌，扫描最下 {scan} 个。").format(
                count=len(centers), scan=len(to_click)
            )
        )
        clicked = 0
        for column, badge_y in to_click:
            # 点击点落在数字牌上方（立绘/底座），属同一张可点击的奇波卡片。
            click_y = badge_y - _BADGE_CLICK_UP
            ok, frame = self._click_slot_until_selected(
                column,
                click_y,
                settle,
                badge_y=badge_y,
            )
            if not ok or frame is None:
                self.log_info(
                    self.tr("数字牌[{column},{row}] 点击后卡片未选中，跳过。").format(
                        column=round(column), row=round(badge_y)
                    )
                )
                continue
            # 配置保护名单时必须先成功读到名字，才能判断是否在名单中。
            # 名字读取失败（有界重试后仍空）不得当成「未命中」而继续解锁。
            # 审查意见(P2)：名字读空不能阻断独立的闪光上锁规则——闪光必须保留
            # 锁定，与名字是否可读无关。故这里不 continue，只记 name_ok=False，
            # 让下面的闪光判定照常执行；仅解锁路径据此跳过。
            if protected_names:
                name, name_ok = self._read_detail_name_with_retry(frame, settle)
                if not name_ok:
                    self.log_info(
                        self.tr("奇波[{column},{row}] 名字读取失败，跳过解锁以避免误解锁保护名单。").format(
                            column=round(column), row=round(badge_y)
                        )
                    )
            else:
                name = self._read_detail_name(frame)
                name_ok = True
            clicked += 1

            # 名字保护名单：命中则强制上锁（即使单独异色/星彩也不解锁）。
            # 这样名单里的奇波用起来就是"锁定"语义：原本解锁的会被锁上，
            # 原本已锁的保持不变（_set_locked 内部判等不会重复点击）。
            if name and protected_names and name_matches(name, protected_names):
                # 区分「原本已锁 / 点击成功」与「点击被拒绝」：_set_locked 对
                # 已处于目标态也返回 False，旧日志无条件声称已上锁会误导操作者。
                already_locked = self._is_locked(frame)
                locked = self._set_locked(frame, True)
                if locked:
                    changed += 1
                if already_locked or locked:
                    self.log_info(
                        self.tr("奇波[{column},{row}] {name} 在名字保护名单中，已确认上锁。").format(
                            column=round(column), row=round(badge_y), name=name
                        )
                    )
                else:
                    self.log_info(
                        self.tr("奇波[{column},{row}] {name} 在名字保护名单中，但无法确认已上锁。").format(
                            column=round(column), row=round(badge_y), name=name
                        )
                    )
                continue

            flash = self._is_flash(frame)
            if flash is None:
                # 图标读不到 != 确认不闪光：跳过解锁，避免解除受保护奇波。
                self.log_info(
                    self.tr("奇波[{column},{row}] 闪光图标识别不确定，跳过解锁。").format(
                        column=round(column), row=round(badge_y)
                    )
                )
                continue
            # 闪光异色/星彩 -> 保留锁定；单独异色/星彩 -> 解锁。
            # 审查意见(P1)：解锁必须传守卫，在同一张有效新帧上复核筛选/选中/
            # 闪光/名字保护，避免详情延迟刷新后把上一只的决定用到闪光或名单个体。
            if flash:
                # 闪光：无论名字是否可读都保留锁定（独立保护规则）。
                locked = self._set_locked(frame, True)
            elif not name_ok:
                # 名字读取失败且非闪光：禁止解锁（不得当成未命中保护名单）。
                locked = False
            else:

                def clean_guard(
                    _write_frame,
                    _column=column,
                    _click_y=click_y,
                    _badge_y=badge_y,
                ) -> bool:
                    return self._clean_unlock_guard(_column, _click_y, _badge_y, protected_names or [], settle)

                locked = self._set_locked(frame, False, guard=clean_guard)
            if locked:
                changed += 1
                kind = self.tr("闪光") if flash else self.tr("单独")
                self.log_info(
                    self.tr("奇波[{column},{row}] {name} {kind} -> {action}").format(
                        column=round(column),
                        row=round(badge_y),
                        name=name,
                        kind=kind,
                        action=self.tr("锁定") if flash else self.tr("解锁"),
                    )
                )
        if stats is not None:
            stats.update(detected=len(centers), clicked=clicked)
        return changed

    def _clean_type(
        self,
        type_name: str,
        settle: float,
        protected_names: list[str] | None = None,
    ) -> int:
        """对单一特殊类型执行：筛选 -> 逐格解锁单独/保留闪光 -> 下滑到底。

        ``protected_names`` 命中名字的奇波强制上锁（即使单独异色/星彩）。
        """
        self.log_info(self.tr("开始清理类型：{name}").format(name=type_name))
        if not self._open_filter():
            self.log_info(self.tr("未能打开筛选面板，跳过。"))
            return 0
        # 面板一旦打开就必须关闭，否则后续类型/下一次运行会停在筛选面板上。
        # 用 try/finally 保证即使中途异常（如 OCR 抛错）也会退出面板。
        try:
            # 面板滚动位置不固定：向上滚找「所有小屋」已在 _open_filter 完成。
            # 这里向下滚动找特殊类型按钮。
            if not self._find_and_click(type_name, scroll_dir=-3, max_scroll=12):
                return 0
            # 审查意见：类型核对必须在点「确认」之前、面板仍打开时做。实机证据
            # （dev_frames/st_filter_confirmed.png）显示筛选生效后左下角状态区只有
            # 「奇波筛选中」，没有「异色/星彩」文字；旧实现在确认后读状态区类型词，
            # 会恒 False 导致清理模式完全失效。面板内类型按钮的选中态（深色高亮）
            # 才是"本轮确认的类型"和"唯一生效类型"的可验证证据。
            if not self._filter_scope_ok(type_name):
                self.log_info(self.tr("未能确认筛选类型为 {name}，跳过该类型以避免误解锁。").format(name=type_name))
                return 0
            # 确认按钮在面板底部固定位置。
            if not self._find_and_click("确认", scroll_dir=0, max_scroll=0):
                return 0
            self.sleep(1.0)
            if not self._filter_active():
                self.log_info(self.tr("筛选未生效，跳过该类型。"))
                return 0

            total = 0
            # 不按名字跨屏去重：同名不同个体必须都处理。重复出现的个体由
            # _set_locked 的目标状态判等，已是目标态时不会重复点击（审查意见）。
            sx, sy = _GRID_ROI[0] + 200, _GRID_ROI[1] + 200
            first = True
            for _ in range(120):  # 最多 120 屏，防止异常时死循环
                # 等滚动动画停稳后再扫描，避免动画中途按固定坐标点到空格。
                self._wait_grid_settled()
                before = self._grid_frame()
                # 首屏全扫；之后每屏只扫最下面两排。奇波从底部进入视野，
                # 每滑一次（约 0.7 行）就扫一次最下两排，新露出的行必被覆盖，
                # 既不会漏扫半排，也不用每屏从头重扫全部行。
                total += self._scan_clean_screen(
                    settle,
                    None if first else 2,
                    protected_names=protected_names,
                )
                first = False
                self.scroll_relative(sx / 800, sy / 450, -3)
                # 滚动后等画面停稳再取帧比对，避免动画中途的帧差误判为"还有更多"。
                self._wait_grid_settled()
                after = self._grid_frame()
                if grid_changed(before, after):
                    continue
                # 画面看似没变化：可能是新行只露出半排而卡住。按用户要求
                # "找不到就再滑一次再识别"，再滑一格复检；若还能滑动，
                # 下一轮循环会扫描这次新露出的行，而不是误判到底提前退出。
                self.scroll_relative(sx / 800, sy / 450, -3)
                self._wait_grid_settled()
                probe = self._grid_frame()
                if grid_changed(after, probe):
                    self.log_info(self.tr("本屏未找到新行，再下滑一次后继续识别。"))
                    continue
                self.log_info(self.tr("已滑到筛选列表底部，停止下滑。"))
                break
            return total
        finally:
            self._close_filter()

    def _run_clean(self) -> None:
        """筛选清理模式：双重确认 -> 进小屋 -> 逐类型清理。"""
        if not (self.config_int(FILTER_UNLOCK_KEY, 0) and self.config_int(FILTER_CONFIRM_KEY, 0)):
            self.log_info(self.tr("请先开启「解锁单独异色/星彩」并勾选风险确认后再运行。"))
            return
        self.log_info(self.tr("【警告】将解锁单独异色/星彩，并自动上锁闪光异色/星彩！"))
        filter_type = self.config_str(FILTER_TYPE_KEY, "异色")
        # 「异色和星彩」是两个具体类型的组合，必须展开成 ("异色","星彩") 分别筛选。
        # 旧实现把 FILTER_TYPES（含组合选项本身）整体拿来跑，第三个 "异色和星彩"
        # 不是有效的筛选按钮，会在 _TEXT_PATTERNS 里 KeyError 崩溃。
        types = ("异色", "星彩") if filter_type == BOTH_TYPES else (filter_type,)
        settle = self.config_float("_识别等待(秒)", 0.35)
        # 名字保护名单：命中的奇波强制上锁（即使是单独异色/星彩，原本解锁的也锁上）。
        protected_names = parse_name_targets(self.config_str(FILTER_NAME_KEY, ""))
        self.log_info(self.tr("奇波筛选清理 类型={types}").format(types=types))
        if protected_names:
            self.log_info(self.tr("名字保护名单：{names}").format(names="、".join(protected_names)))
        if not self._try_enter_hut():
            raise WaitFailedException(self.tr("未能进入奇波小屋界面，请手动打开该界面后重试。"))
        total = 0
        try:
            for type_name in types:
                total += self._clean_type(type_name, settle, protected_names)
        finally:
            # 无论正常结束还是中途异常，都用一次 ESC 退出筛选、回到普通奇波小屋界面。
            self.log_info(self.tr("清理结束，按 ESC 返回普通小屋界面。"))
            self.send_key("esc", down_time=0.09)
            self.sleep(0.3)
        self.info_set(self.tr("已处理奇波"), str(total))

    # ── 奇波进化模式 ──
    def _has_continue_text(self, frame) -> bool:
        """结果页是否仍有「点击继续/结束」提示（五语言匹配）。"""
        try:
            texts = self.ocr(frame=frame, det=True)
            continue_words = self._ocr_lang_texts("click_continue") + self._ocr_lang_texts("click_end")
            words = continue_words or list(_EVO_CONTINUE_TEXTS)
            return any(any(word in item.name for word in words) for item in texts)
        except Exception:
            return False

    def _evo_wait_animation(self, settle: float) -> bool:
        """等动画播完并逐屏点「点击继续/结束」，返回是否已回到稳定详情。

        不主动跳过动画（不同奇波动画颜色/时长各异，跳过可能误触）。实机确认流程：
        点确认 → 满屏高饱和过场 → 结果页 → 战力页 → 详情，结果页与战力页底部都有
        「点击继续/结束」。每屏都先 OCR 确认文字再点，绝不盲点。

        审查意见：旧实现等待轮次耗尽后仍正常返回，调用方会在动画/结果页上继续
        点击下一格。现在只有在「无继续文字 + 非动画 + 详情名字可读」时才返回
        True；等待耗尽返回 False，调用方必须中止当前进化流程。
        """
        self.sleep(0.5)
        # 先等动画/结果页出现（满屏高饱和），再开始逐屏点「点击继续」。
        seen_anim = False
        for _ in range(60):
            frame = self.next_frame()
            if frame is None or self.is_loading_screen(frame):
                self.sleep(0.2)
                continue
            if evolution_animation_active(frame):
                seen_anim = True
                break
            self.sleep(0.2)
        # 逐屏推进：有「点击继续」就点，直到文字消失且画面不再是动画。
        # continued 记录是否真的推进过结果页，作为「进化已发生」的佐证；
        # 供调用方区分已证实完成与结果未知（审查意见）。
        continued = False
        x, y = _EVO_CONTINUE_CLICK
        for _ in range(12):
            frame = self.next_frame()
            if frame is None or self.is_loading_screen(frame):
                self.sleep(0.2)
                continue
            has_continue = self._has_continue_text(frame)
            if has_continue:
                # 输入层可能拒绝点击；被拒绝就再等一轮，不能当成已推进。
                if self.click_relative(x / 800, y / 450) is False:
                    self.sleep(0.2)
                    continue
                continued = True
                self.sleep(settle)
                continue
            # 没有「点击继续」：若仍在满屏动画（可能过渡帧），再等一轮。
            if seen_anim and evolution_animation_active(frame):
                self.sleep(0.2)
                continue
            # 审查意见：观察过场动画(seen_anim)才是"进化已发生"的画面佐证；
            # 仅点了一次通用「继续」文案(continued)不足以证实进化——结果页/其它
            # 弹窗也可能有该词。故 completed 只认 seen_anim，continued 仍用于流程推进。
            if self._read_detail_name(frame) and not evolution_animation_active(frame):
                self._evo_last_wait = {
                    "animation_seen": bool(seen_anim),
                    "continued": bool(continued),
                    "detail_restored": True,
                    "frame": frame,
                }
                return True
            self.sleep(0.2)
        # 收尾：再给详情面板最多 ~2s 稳定，仍读不到有效详情就判超时。
        # 审查意见(P1)：结果页仍有「点击继续/结束」时（如推进点击被拒），
        # 即使能读到名字也不是"已恢复详情"，不能据此放行下一次进化。
        for _ in range(10):
            f = self.next_frame()
            if (
                f is not None
                and not self.is_loading_screen(f)
                and not self._has_continue_text(f)
                and self._read_detail_name(f)
                and not evolution_animation_active(f)
            ):
                self._evo_last_wait = {
                    "animation_seen": bool(seen_anim),
                    "continued": bool(continued),
                    "detail_restored": True,
                    "frame": f,
                }
                return True
            self.sleep(0.2)
        self._evo_last_wait = {
            "animation_seen": bool(seen_anim),
            "continued": bool(continued),
            "detail_restored": False,
        }
        return False

    def _evo_confirm_dialog(self, settle: float) -> bool:
        """点击进化图标准备后，等待「奇波成长」确认框并点确认。返回是否确认成功。

        弹窗出现前有一小段延迟；用 OCR 读标题确认弹窗真的出现，避免误点到详情。
        实机踩坑：ONNX 检测模型对「只圈弹窗」的小裁剪图识别会返回空，必须用足够大的
        区域（上半屏）才能稳定读到「奇波成长」。若在有限等待内没等到弹窗，返回 False。
        """
        x1, y1, x2, y2 = _EVO_DIALOG_OCR_X
        evo_titles = self._ocr_lang_texts("evolve_title") or [_EVO_DIALOG_TITLE]
        evo_bodies = self._ocr_lang_texts("evolve_confirm_body") or ["确认要继续"]
        confirm_words = self._ocr_lang_texts("confirm") or ["确认"]
        for _ in range(12):
            frame = self.next_frame()
            if frame is None or self.is_loading_screen(frame):
                self.sleep(0.15)
                continue
            try:
                texts = self.ocr(x=x1, y=y1, to_x=x2, to_y=y2, frame=frame, det=True)
            except Exception:
                texts = []
            # 审查意见(P1)：名字栏（y≈0.13）也会 OCR 出「奇波成长」，仅靠文字
            # 子串匹配会误点。必须在**同一帧**核对：标题落在弹窗标题带、有进化
            # 专属正文、且弹窗内确认按钮也存在，再点定位到的按钮（非固定坐标）。
            # 图标点击被吞/其它弹窗遮挡时三个证据不会同时成立，绝不盲点。
            title_hit = body_hit = False
            confirm_box = None
            for item in texts:
                name = getattr(item, "name", "") or ""
                cx = cy = None
                if all(hasattr(item, attr) for attr in ("x", "y", "width", "height")):
                    try:
                        cx = (float(item.x) + float(item.width) / 2) / frame.shape[1]
                        cy = (float(item.y) + float(item.height) / 2) / frame.shape[0]
                    except (TypeError, ValueError, ZeroDivisionError):
                        cx = cy = None
                if any(t in name for t in evo_titles) and cy is not None and _in_band(cy, _EVO_DIALOG_TITLE_Y):
                    title_hit = True
                if any(b in name for b in evo_bodies) and cy is not None and _in_band(cy, _EVO_DIALOG_BODY_Y):
                    body_hit = True
                if (
                    confirm_box is None
                    and any(w in name for w in confirm_words)
                    and cx is not None
                    and cy is not None
                    and _in_band(cx, _EVO_DIALOG_CONFIRM_X)
                    and _in_band(cy, _EVO_DIALOG_CONFIRM_Y)
                ):
                    confirm_box = item
            if not (title_hit and body_hit and confirm_box is not None):
                self.sleep(0.15)
                continue
            # 点 OCR 定位到的确认按钮中心，而非固定坐标——弹窗位置可能微调。
            if self.click(confirm_box) is False:
                self.sleep(0.15)
                continue
            # 审查意见：确认点击被接受后不在此处等待。settle 等待移到
            # _evolve_detail 计数之后、try 内执行——否则这里 sleep 抛异常
            # （如任务停止）会让已发出的不可逆请求来不及计入统计。
            return True
        return False

    def _evo_bump(self, *, confirmed: int = 0, requested: int = 0, unknown: int = 0) -> None:
        """事件发生时立即累加运行级统计，异常退出也保留在途请求（审查意见）。

        确认点击成功发送就记 requested；结果明确（证实/超时/无证据）再记
        confirmed/unknown。这样即使随后动画等待或下一格处理抛异常，
        ``_run_evolve`` 的 finally 仍能从运行级记录里读到已发出的请求。
        """
        total = self._evo_run_stats[0]
        self._evo_run_stats[0] = EvolveResult(
            int(total) + confirmed,
            total.requested + requested,
            total.unknown + unknown,
        )

    def _evolve_detail(self, settle: float) -> EvolveResult:
        """当前详情：反复进化到不可进化为止，分别返回已证实/已请求/结果未知次数。

        审查意见：发出确认点击只是「已请求」，等待超时是「结果未知」，只有
        回到稳定详情且观察到进化过场/结果页证据才算「已证实完成」，否则操作者
        无法用任务结果核对不可逆操作的实际游戏状态。

        「部分奇波可进化两次」：完成一次进化、动画结束后回到详情，重新检测
        进化图标；只要仍可进化就再点一次，直到图标变为灰白火焰（不可进化）。
        判定完全依赖详情面板的进化图标（实时画面），不依赖任何网格红点颜色。
        """
        confirmed = requested = unknown = 0
        # 每次循环开头都重新取帧判定图标，保证二次进化复查用实时画面。
        for _ in range(4):  # 最多 4 次进化（正常 1-2 次），防止异常死循环
            frame = self.next_frame()
            if frame is None or self.is_loading_screen(frame):
                break
            if not evolve_icon_available(frame):
                break
            # 审查意见(P1)：记录确认前的图标签名（青/黄闪电像素数），作为
            # "同一只是否真的进入下一阶段"的可核对证据。名字/战力都不是标识。
            before_sig = evolve_icon_signature(frame)
            ix, iy = _EVO_ICON_CLICK
            self.click_relative(ix / 800, iy / 450)
            self.sleep(0.25)
            if not self._evo_confirm_dialog(settle):
                # 二次进化时确认框偶发延迟出现：重试一轮（重新点图标 + 再等弹窗），
                # 避免"明明还可进化却被跳过"（实测日志多次出现"未出现进化确认框"）。
                # 若首次其实已点下确认（弹窗被 OCR 漏读），动画中再点图标不会命中，安全。
                self.sleep(0.3)
                if not self._evo_confirm_dialog(settle):
                    self.log_info(self.tr("未出现进化确认框，跳过本次进化。"))
                    break
            requested += 1
            # 确认已成功发送，立即记入运行级记录：此后任何异常都不能丢掉这个请求。
            self._evo_bump(requested=1)
            try:
                # 审查意见：settle 等待从 _evo_confirm_dialog 移到这里（计数之后、
                # try 内）。确认点击被接受后，任何等待异常都发生在计数之后，
                # 这个不可逆请求仍会被记为「已请求」并按异常路径记为「结果未知」。
                self.sleep(settle)
                animation_done = self._evo_wait_animation(settle)
            except Exception:
                # 审查意见(P2)：确认后进入等待就抛异常时，这个在途请求结果未知；
                # 登记未知后原样抛出，既保留核对记录又不吞异常。
                self._evo_bump(unknown=1)
                raise
            if not animation_done:
                # 等待耗尽说明还停在动画/结果页：不能当作已恢复详情继续点图标。
                unknown += 1
                self._evo_bump(unknown=1)
                self.log_info(self.tr("等待进化动画结束超时，本次进化结果未知，中止后续进化。"))
                self._evo_aborted = True
                break
            # 审查意见：画面过场/「继续」点击只是佐证，不是游戏的进化提交回执；
            # 也不核对返回的是否原对象（同种奇波名字相同、战力非编号）。因此只有
            # "明确观察到过场动画 且 详情已恢复"才算「已证实完成」；缺任一证据
            # 或 wait_info 缺失，一律记为「结果未知」，绝不虚报完成。
            wait_info = getattr(self, "_evo_last_wait", None)
            # 审查意见(P1)：一帧高饱和过场 + 回到同名同图标的详情，不足以证明
            # 进化真的发生了。要求确认前后的图标签名不同（阶段已变化），或恢复
            # 后的详情图标已不可进化（到达最终阶段）。证据不足一律记未知并停止。
            restored_frame = wait_info.get("frame") if wait_info else None
            after_sig = evolve_icon_signature(restored_frame)
            # 稳定详情上的图标信号必须与确认前不同（阶段已变化）；读不到帧则无证据。
            stage_changed = after_sig is not None and (before_sig is None or after_sig != before_sig)
            if (
                wait_info is not None
                and wait_info.get("animation_seen", False)
                and wait_info.get("detail_restored", False)
                and stage_changed
            ):
                confirmed += 1
                self._evo_bump(confirmed=1)
            else:
                unknown += 1
                self._evo_bump(unknown=1)
                # 审查意见(P1)：结果不明时不能再点下一次确认。否则图标仍可用时
                # 同一轮会反复提交（实测 4 次请求/4 次未知），不可逆操作风险极高。
                # 保留待核对记录并中止后续进化；只有明确证实完成才允许二次进化复查。
                self.log_info(self.tr("回到详情但未核实进化阶段变化，本次结果标记为未知，停止后续进化。"))
                self._evo_aborted = True
                break
        return EvolveResult(confirmed, requested, unknown)

    def _scan_evolve_screen(self, settle: float) -> int:
        """扫描当前页所有奇波（按数字牌），逐个点开详情，可进化则进化。

        不再依赖网格「红点」颜色：实测红点检测既会漏（感叹号被白色高光切成多块、
        面积不一），又会误检（火系奇波立绘的橙红火焰与红点相近）。改用数字牌定位
        每一只奇波，逐个点开后看详情面板的进化图标判定——这是 100% 可靠的判据，
        因为「没奇波就没数字牌」「可进化才有棕圆+青黄闪电图标」，且不受立绘颜色影响。

        返回本页的 ``EvolveResult``（已证实/已请求/结果未知）。进化不改变奇波
        位置，故每页扫一次即可。
        """
        screen = self.next_frame()
        if screen is None or self.is_loading_screen(screen):
            return EvolveResult(0, 0, 0)
        centers = detect_badge_centers(screen)
        self.log_info(self.tr("本页检测到 {count} 个奇波，逐个检查进化图标。").format(count=len(centers)))
        changed = 0
        requested = 0
        unknown = 0
        for column, badge_y in centers:
            if self._evo_aborted:
                break
            click_y = badge_y - _BADGE_CLICK_UP
            ok, frame = self._click_slot_until_selected(
                column,
                click_y,
                settle,
                badge_y=badge_y,
            )
            if not ok or frame is None:
                continue
            # 卡片高亮选中态才是"点中"判据，名字只用于日志；同种奇波名字相同
            # 也不会导致反复偏移点击或漏掉后一个个体（审查意见）。
            if not evolve_icon_available(frame):
                continue
            name = self._read_detail_name(frame)
            self.log_info(self.tr("发现可进化奇波：{name}。").format(name=name or "?"))
            result = self._evolve_detail(settle)
            changed += result
            requested += getattr(result, "requested", result)
            unknown += getattr(result, "unknown", 0)
            if self._evo_aborted:
                break
            # 进化动画结束后等详情稳定，避免残留过渡帧影响下一格判定。
            self._wait_grid_settled()
        return EvolveResult(changed, requested, unknown)

    def _run_evolve(self) -> None:
        """奇波进化：双重确认 -> 进小屋 -> 逐页遍历所有奇波详情判定并进化。"""
        if not (self.config_int(EVOLVE_ENABLE_KEY, 0) and self.config_int(EVOLVE_CONFIRM_KEY, 0)):
            self.log_info(self.tr("请先开启「执行奇波进化」并勾选进化不可逆风险确认后再运行。"))
            return
        self.log_info(self.tr("【警告】奇波进化不可逆！将逐只检查所有奇波并进化所有可进化者。"))
        if not self._try_enter_hut():
            raise WaitFailedException(self.tr("未能进入奇波小屋界面，请手动打开该界面后重试。"))
        settle = self.config_float("_识别等待(秒)", 0.35)
        # 审查意见：进化不可逆，若等待/扫描/翻页中异常退出，操作者仍需看到
        # 已累计的「已请求/已证实/结果未知」记录。用可变容器在 try/finally 中
        # 始终发布，异常也不会丢失游戏已收到的进化请求线索。
        accumulator = [EvolveResult(0, 0, 0)]
        # 运行级记录在每次运行开头重置；事件发生时立即累加，异常也能保留在途请求。
        self._evo_run_stats = [EvolveResult(0, 0, 0)]
        self._evo_aborted = False
        try:
            for page in range(_EVO_MAX_PAGES):
                self._wait_grid_settled()
                frame = self.next_frame()
                if frame is None or self.is_loading_screen(frame):
                    break
                # 进化不改变奇波位置，每页扫一次即可。
                page_result = self._scan_evolve_screen(settle)
                total = accumulator[0]
                accumulator[0] = EvolveResult(
                    total + page_result,
                    total.requested + getattr(page_result, "requested", page_result),
                    total.unknown + getattr(page_result, "unknown", 0),
                )
                self.log_info(
                    self.tr("第 {page} 页已证实完成 {count} 次进化。").format(page=page + 1, count=page_result)
                )
                if self._evo_aborted:
                    self.log_info(self.tr("进化流程因界面等待超时提前结束。"))
                    break
                # 翻到下一页小屋；没有下一页则停止。
                # 审查意见(P2)：翻页点击被输入层拒绝(False)时网格当然不变，不能
                # 就此误报"已到最后一页"而漏扫后续页。被拒时节流重试。
                nx, ny = _EVO_NEXT_PAGE_CLICK
                clicked = False
                for _attempt in range(3):
                    if self.click_relative(nx / 800, ny / 450) is False:
                        self.sleep(settle)
                        continue
                    clicked = True
                    break
                if not clicked:
                    self.log_info(self.tr("翻页点击多次被拒绝，停止扫描（未误判为末页）。"))
                    break
                # 审查意见(P2)：翻页可能晚一帧生效，settle 后第一帧仍是旧页。
                # 通过 self.loop 回读页码（页码在网格比较区域外），确认页码变化
                # 才算翻页成功；始终读不到页码则报告扫描未完成，不误报末页。
                before_page = self._read_page(self.next_frame())
                page_advanced = False
                saw_page = False
                for pf in self.loop(3, raise_if_time_out=False):
                    if pf is None or self.is_loading_screen(pf):
                        continue
                    cur = self._read_page(pf)
                    if cur is None:
                        continue
                    saw_page = True
                    if before_page is None or cur != before_page:
                        page_advanced = True
                        break
                if not saw_page:
                    self.log_info(self.tr("翻页后未读到页码，扫描未完成，停止翻页。"))
                    break
                if not page_advanced:
                    self.log_info(self.tr("已到最后一页，停止翻页。"))
                    break
        finally:
            # 页面累计（正常返回）与运行级事件记录（含在途请求）逐字段取最大值：
            # 正常退出两者一致；异常退出时页面累计可能缺页，运行级记录兜底保证
            # 已发出的确认请求与已明确的结果不丢失（审查意见）。
            paged = accumulator[0]
            live = self._evo_run_stats[0]
            total = EvolveResult(
                max(int(paged), int(live)),
                max(paged.requested, live.requested),
                max(paged.unknown, live.unknown),
            )
            self.log_info(
                self.tr("进化结束：已请求 {requested} 次，已证实完成 {confirmed} 次，结果未知 {unknown} 次。").format(
                    requested=total.requested, confirmed=int(total), unknown=total.unknown
                )
            )
            self.info_set(self.tr("已进化次数"), str(int(total)))
            self.info_set(self.tr("结果未知次数"), str(total.unknown))

    def run(self) -> None:
        mode = self.config_str(WORK_MODE_KEY, MODE_ATTR)
        if mode == MODE_CLEAN:
            self._run_clean()
            return
        if mode == MODE_EVOLVE:
            self._run_evolve()
            return
        self._run_attr_lock()

    def _run_attr_lock(self) -> None:
        requirement = {key: self.config_str(key, "关闭") for key in STAT_KEYS}
        # 名字目标：用户填的名字 + 周本预设 + 珍迹预设。
        name_targets = parse_name_targets(self.config_str(NAME_CONFIG_KEY, ""))
        # 永不解锁名单：用户手动锁定/想保留的奇波填这里。画面无法区分锁定来源，
        # 这是显式可验证的保护规则，解锁前逐只核对（审查意见）。
        never_unlock_targets = parse_name_targets(self.config_str(NEVER_UNLOCK_KEY, ""))
        if self.config_int(WEEKLY_BOSS_KEY, 0):
            name_targets.extend(normalize_name(n) for n in WEEKLY_BOSS_NAMES)
        if self.config_int(RARE_PRESET_KEY, 0):
            name_targets.extend(normalize_name(n) for n in RARE_PRESET_NAMES)
        if not any(value != "关闭" for value in requirement.values()) and not name_targets:
            self.log_info(self.tr("请至少设置一项属性等级或要上锁的名字。"))
            return
        max_page = self.config_int("扫描页数", 20)
        settle = self.config_float("_识别等待(秒)", 0.35)
        # 解锁需两个开关同时开启（配置里已用 sub_configs 做折叠二次确认），
        # 缺一不可。运行时再强警告一次，确保用户明确知晓风险。
        unlock_enabled = bool(self.config_int("⚠️解锁未达标奇波", 0) and self.config_int("⚠️我已了解解锁风险", 0))
        self.log_info(
            f"奇波管理 规则={requirement} 页数={max_page} 名字目标={name_targets} 永不解锁={never_unlock_targets}"
        )
        if unlock_enabled:
            self.log_info(self.tr("【警告】已开启解锁：未达标的普通奇波将被解锁（奇特奇波与永不解锁名单除外）！"))

        # 若在主界面等其它界面启动，自动尝试进入奇波小屋（P -> Alt+图标）。
        if not self._try_enter_hut():
            raise WaitFailedException(self.tr("未能进入奇波小屋界面，请手动打开该界面后重试。"))

        # 只需读到页码即可确定起始页并立即开始扫描。不要在此要求六维可读：
        # 玩家可能已点选某只奇波、详情面板正在切换，等待六维会白等数秒；六维
        # 会在 _scan_slot 中逐只点击后读取，不依赖启动瞬间的详情状态。
        start = None
        for frame in self.loop(10, raise_if_time_out=False):
            if frame is None or self.is_loading_screen(frame):
                continue
            start = self._read_page(frame)
            if start is not None:
                break
        if start is None:
            raise WaitFailedException(self.tr("未检测到奇波小屋界面，请先打开该界面。"))

        locked = 0
        unlocked = 0
        page = start
        while page <= max_page:
            self.log_info(f"开始扫描第 {page} 页")
            for row in _GRID_ROWS:
                for column in _GRID_COLUMNS:
                    action = self._scan_slot(
                        column,
                        row,
                        requirement,
                        settle,
                        unlock_enabled,
                        name_targets,
                        never_unlock_targets=never_unlock_targets,
                    )
                    # 审查意见：上锁与解锁是相反方向的变更，不能都算作「已锁定」。
                    if action == SLOT_LOCKED:
                        locked += 1
                    elif action == SLOT_UNLOCKED:
                        unlocked += 1
            if page >= max_page:
                break
            if not self._goto_next_page(page + 1):
                self.log_info(self.tr("未能从第 {page} 页翻到下一页，提前结束扫描。").format(page=page))
                break
            page += 1
        self.log_info(
            self.tr("属性管理结束：上锁 {locked} 只，解锁 {unlocked} 只。").format(locked=locked, unlocked=unlocked)
        )
        self.info_set(self.tr("已锁定奇波"), str(locked))
        self.info_set(self.tr("已解锁奇波"), str(unlocked))
