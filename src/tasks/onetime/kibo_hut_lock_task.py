"""奇波管理：按「工作模式」切换三种互斥、各自单独运行的奇波管理方式。

识别全部来自实时游戏画面（六维等级、锁定状态、名字、闪光星、筛选面板按钮），
不使用任何用户提供的截图做模板。坐标以 800x450 为基准，运行时按分辨率换算。

模式一「属性/名字管理」（默认）：
- 从当前页扫到第 N 页；六维任一项达标、或名字命中即锁定。名字支持前缀匹配
  （填"森彩灵蝶"命中"星彩森彩灵蝶"）、繁简互转、英文忽略大小写；可用周本
  （阿玛尔蒂亚、柯瑞夏）、珍迹（绒心布里尼、星云伊欧）预设。
- 默认绝不解锁；仅在显式开启双重确认后，才解锁"未达标且非奇特且名字未命中"
  的奇波。名字命中的奇波、玩家手动锁定的奇波永不解锁。
- 奇特奇波（单独闪光/单独异色/闪光星彩/闪光异色等全部组合）防呆：无论属性
  是否达标都强制上锁——即使被筛选清理或手动解锁过，属性管理也会重新锁上，
  防止珍贵奇波被误解锁后遗漏。已是锁定态则保持，不重复点击。
- 名字匹配仅保证简中汉字稳定（opencc t2s + 英文大小写）；日文假名/日文服务器
  OCR 不保证，不建议依赖。

模式二「筛选清理」：
- 通过游戏内筛选面板（漏斗）选「所有小屋」+ 特殊类型（异色/星彩），逐格扫描：
  详情首位有金色闪光星 = 闪光异色/星彩（保留锁定），否则 = 单独异色/星彩（解锁）。
  筛选列表往下滑到底自动停止（下滑前后网格帧差极小即视为到底）。
- 点击目标来自实时帧检测的每个奇波「等级数字牌」中心，而非固定行坐标：下滑后
  网格平移、底行奇波较矮都能准确命中，且只点检测到的位置，绝不点空气。
- 面板滚动位置不固定，用 OCR 按文字定位按钮；识别不到就往上滑面板继续找。
- 涉及解锁，需同时开启「解锁单独异色/星彩」+「我已了解解锁风险」才运行，
  运行时再告警一次。此模式无「扫描页数」配置。

模式三「奇波进化」：
- 逐页扫描网格卡片右上角的红色「可进化」圆点，点红点选中该奇波；详情面板
  名字栏左侧的圆形图标为「棕圆+青黄闪电」= 可进化，「灰白火焰」= 不可进化。
- 点进化图标 -> 弹「奇波成长」确认框 -> 点确认 -> 进化过场动画（点画面跳过）
  -> 回到详情后复查图标：部分奇波可进化两次，仍可进化就继续点，直到不可进化。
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
WEEKLY_BOSS_KEY = "预设：上锁周本奇波"
RARE_PRESET_KEY = "预设：上锁珍迹奇波"
# 周本奇波预设名字（图片实机确认：阿玛尔蒂亚、柯瑞夏）。
WEEKLY_BOSS_NAMES = ("阿玛尔蒂亚", "柯瑞夏")
# 珍迹奇波预设名字（图片实机确认：绒心布里尼、星云伊欧）。
RARE_PRESET_NAMES = ("绒心布里尼", "星云伊欧")

# OCR 常把花体 S/SS/SSS 读成单个 S；字母表用于识别普通等级。
_GRADE_RE = re.compile(r"^(SSSS|SSS|SS|S|[A-D])")
# 页码固定为左下角标题前的两位数字（可改名的是后面的名字，页码不可改）。
# 只取文本开头连续数字的前两位，避免把改名后的名字里的数字当成页码。
_PAGE_RE = re.compile(r"(\d+)")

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
    "确认": re.compile(r"确认"),
    "筛选中": re.compile(r"筛选中"),
}
# 页码框：从锁定图标右侧起，只覆盖"NN 名字"标题行。起点 x=45 跳过锁定图标
# （旧值 x=25 会把图标 OCR 成 '8'，与页码拼成 '815...' 导致页码识别错误）。
# 名字可任意改名/含数字/留空，均不影响：页码始终是开头两位数字。
_PAGE_BOX = (45, 406, 150, 428)
# 奇波小屋入口图标（右上角兔子，对应默认快捷键 P）。图标右上角红点有时不出现，
# 故不依赖红点定位，用固定相对坐标点击；是否进入成功一律以左下角页码为准。
_HUT_ICON_CLICK = (742, 20)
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
# 相邻两行数字牌的间距（基准像素）：实机约 68px，用于搜索整块网格的行相位。
_BADGE_ROW_SPACING = 68
# 点击点相对数字牌中心的上移量（基准）：落在立绘/底座上，属于整张奇波卡片。
_BADGE_CLICK_UP = 20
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
_EVO_MAX_PAGES = 40  # 最多翻页数，防止异常死循环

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
    outline = (
        (r > 60) & (r < 160) & (g > 30) & (g < 110) & (b < 80)
        & (r > g + 15) & (g > b + 10)
    )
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


def parse_page(text: str) -> int | None:
    """从标题 OCR 文本提取页码，例如 ``08 奇波小屋`` -> ``8``。

    小屋名字可被玩家任意改名（文字、数字、留空均可），页码固定是标题开头
    两位数字。这里只取文本中第一段连续数字的前两位，因此：
    - ``16 123``（名字改为数字）-> 16
    - ``08奇波小屋`` -> 8
    - ``允许完全访问``（无页码的噪声）-> None
    """
    match = _PAGE_RE.search(text)
    if not match:
        return None
    digits = match.group(1)
    # 页码体系为 01-80，最多两位；多出的数字属于改名后的名字。
    return int(digits[:2])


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


def name_matches(ocr_name: str, targets: list[str]) -> bool:
    """OCR 名字命中任一目标即 True；用子串匹配以兼容前缀。

    例如目标「森彩灵蝶」能命中「星彩森彩灵蝶」「异色森彩灵蝶」。
    """
    normalized = normalize_name(ocr_name)
    return bool(normalized) and any(target in normalized for target in targets)


def locked_from_pixels(pixels: np.ndarray) -> bool:
    """锁定图标区域的金色像素数量超过阈值时判定为已锁定。"""
    if pixels.ndim != 3 or pixels.shape[2] < 3:
        return False
    gold = (
        (pixels[:, :, 2] > 190)
        & (pixels[:, :, 1] > 120)
        & (pixels[:, :, 0] < 120)
    )
    return int(np.count_nonzero(gold)) > 30


def is_rare_from_pixels(pixels: np.ndarray) -> bool:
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


def flash_from_pixels(pixels: np.ndarray) -> bool:
    """筛选清理：图标首位是否为金色闪光星（即闪光异色/闪光星彩）。"""
    if pixels is None or pixels.ndim != 3 or pixels.shape[2] < 3:
        return False
    hsv = cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV)
    h, sat, value = cv2.split(hsv)
    gold = (h >= 8) & (h <= 35) & (sat > 60) & (value > 140)
    return int(np.count_nonzero(gold)) > _FLASH_GOLD_MIN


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


def slot_has_kibo(pixels: np.ndarray) -> bool:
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


def slot_has_number_badge(pixels: np.ndarray) -> bool:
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
        return white > 0.001
    return False


def detect_badge_centers(frame: np.ndarray) -> list[tuple[float, float]]:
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
    rx1, ry1, rx2, ry2 = _BADGE_DETECT_ROI

    def cell_score(column: float, y: float) -> float:
        xa = max(0, int((column - _BADGE_CELL_LEFT) * scale_x))
        xb = min(dark.shape[1], int((column + _BADGE_CELL_RIGHT) * scale_x))
        ya = max(0, int((y - _BADGE_CELL_HALF_H) * scale_y))
        yb = min(dark.shape[0], int((y + _BADGE_CELL_HALF_H) * scale_y))
        if xb <= xa or yb <= ya:
            return 0.0
        return float(dark[ya:yb, xa:xb].mean())

    columns = _CLEAN_GRID_COLUMNS
    best_cells: list[tuple[float, float]] = []
    best_key: tuple[int, float] = (0, 0.0)
    # 搜索行相位（基准像素），步长 0.5 足以把行中心落在数字牌上。
    for phase in np.arange(0, _BADGE_ROW_SPACING, 0.5):
        rows = [round(y, 1) for y in np.arange(ry1 + phase, ry2, _BADGE_ROW_SPACING)]
        cells = [
            (float(column), y) for y in rows for column in columns
            if cell_score(column, y) > _BADGE_CELL_DARK_MIN
        ]
        total = sum(cell_score(column, y) for y in rows for column in columns)
        key = (len(cells), total)
        if key > best_key:
            best_key = key
            best_cells = cells
    return sorted(best_cells, key=lambda c: (round(c[1] / 20), c[0]))


def bottom_row_centers(
    centers: list[tuple[float, float]], bottom_rows: int | None,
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


def detect_evolve_dots(frame: np.ndarray) -> list[tuple[float, float]]:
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
    n, _, stats, cents = cv2.connectedComponentsWithStats(red, 8)
    dots: list[tuple[float, float]] = []
    for i in range(1, n):
        x, y, w, hgt, area = stats[i]
        if (
            _EVO_DOT_AREA_MIN <= area <= _EVO_DOT_AREA_MAX
            and _EVO_DOT_WHITE_MIN <= w <= _EVO_DOT_WHITE_MAX
            and _EVO_DOT_WHITE_MIN <= hgt <= _EVO_DOT_WHITE_MAX
        ):
            dots.append((float(cents[i][0] / scale_x), float(cents[i][1] / scale_y)))
    return sorted(dots, key=lambda d: (round(d[1] / 20), d[0]))


def evolve_icon_available(frame: np.ndarray) -> bool:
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


def evolution_animation_active(frame: np.ndarray) -> bool:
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
    orange = ((h >= 3) & (h <= 30) & (s > 120) & (v > 110))
    return float(orange.mean()) > _EVO_ANIM_SAT_MIN


class KiboHutLockTask(BaseGameTask):
    """从当前页扫到第 N 页锁定达标奇波；解锁需双重确认且保护奇特奇波。"""

    ensure_main_on_start = False
    ALLOW_UNLOCK = True  # 允许解锁，但仅在双重确认开启且奇波非奇特时执行。

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = self.tr("奇波管理")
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
                **{
                    key: {"type": "drop_down", "options": list(GRADE_OPTIONS)}
                    for key in STAT_KEYS
                },
                "扫描页数": {"min": 1, "max": 80, "step": 1},
                "_识别等待(秒)": {"min": 0.1, "max": 2.0, "step": 0.05},
                NAME_CONFIG_KEY: {"type": "line_edit"},
                # 双重确认：只有开启了解锁开关，才显示"我已了解风险"确认开关。
                "⚠️解锁未达标奇波": {
                    "sub_configs": {True: ["⚠️我已了解解锁风险"]}
                },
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
                WEEKLY_BOSS_KEY: self.tr("上锁阿玛尔蒂亚、柯瑞夏。"),
                RARE_PRESET_KEY: self.tr("上锁绒心布里尼、星云伊欧。"),
                "⚠️解锁未达标奇波": self.tr("危险：解锁未达标的普通奇波！"),
                "⚠️我已了解解锁风险": self.tr(
                    "二次确认：我已知晓解锁属性未达标的奇波的风险，需同时开启才可正常使用解锁功能"
                ),
                FILTER_TYPE_KEY: self.tr("选择要清理的特殊类型。"),
                FILTER_NAME_KEY: self.tr("名单内奇波强制上锁（即使单独异色/星彩），逗号分隔。"),
                FILTER_UNLOCK_KEY: self.tr("危险：解锁单独异色/星彩，自动上锁闪光！"),
                FILTER_CONFIRM_KEY: self.tr(
                    "我已知晓该功能是专门解锁星彩/闪光奇波使用的，需同时开启才可正常使用。"
                ),
                EVOLVE_ENABLE_KEY: self.tr(
                    "危险：点击所有可进化奇波并点击进化，进化不可逆。"
                ),
                EVOLVE_CONFIRM_KEY: self.tr(
                    "我已知晓进化可能会导致想要培养的奇波提前进化，进化不可逆，需同时开启才可正常使用"
                ),
            }
        )

    def _box(self, coords: tuple[int, int, int, int]):
        x1, y1, x2, y2 = coords
        return self.box_of_screen(x1 / 800, y1 / 450, x2 / 800, y2 / 450)

    def _read_grade_info(
        self, frame
    ) -> tuple[dict[str, str] | None, dict[str, tuple[str, str]]]:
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

    def _try_enter_hut(self) -> bool:
        """若尚未进入奇波小屋，先按 P，失败则按住 Alt 点击右上角图标。

        返回切换后是否已处于小屋界面。P 是默认快捷键；玩家改键后会失效，此时
        用 Alt + 鼠标点击图标（不依赖时有时无的红点）作为兜底入口。
        """
        # 启动瞬间游戏窗口可能尚未恢复可见（ok-ap 重新激活窗口约需 2 秒），
        # 此时取到的帧读不到页码。若据短窗口的"读不到"就判定不在小屋并按 P，
        # 在已打开的小屋界面按 P（toggle）反而会把它关掉。故初始确认给足时间，
        # 只有当较长时间内始终读不到页码，才认为确实不在小屋。
        for frame in self.loop(5, raise_if_time_out=False):
            if self._is_in_hut(frame):
                self.log_info(self.tr("已在奇波小屋界面。"))
                return True
        # 第一步：默认快捷键 P。
        self.log_info(self.tr("未在小屋界面，尝试按 P 进入。"))
        self.send_key("p", down_time=0.09)
        for frame in self.loop(3, raise_if_time_out=False):
            if self._is_in_hut(frame):
                self.log_info(self.tr("按 P 已进入奇波小屋。"))
                return True
        # 第二步：改键兜底——按住 Alt 释放光标，点击右上角兔子图标。
        self.log_info(self.tr("按 P 未进入，尝试按住 Alt 点击右上角奇波小屋图标。"))
        self.send_key_down("alt")
        try:
            self.sleep(0.2)
            x, y = _HUT_ICON_CLICK
            self.click_relative(x / 800, y / 450)
        except Exception as exc:  # 点击失败不应让整个任务崩溃，交给下面的确认流程处理。
            self.log_info(self.tr("点击图标失败：{error}").format(error=exc))
        finally:
            self.send_key_up("alt")
        for frame in self.loop(4, raise_if_time_out=False):
            if self._is_in_hut(frame):
                self.log_info(self.tr("点击图标已进入奇波小屋。"))
                return True
        return False

    def _is_locked(self, frame) -> bool:
        return locked_from_pixels(self._box(_LOCK_BOX).crop_frame(frame))

    def _set_locked(self, frame, target: bool) -> bool:
        """切换锁定状态；当前仅允许锁定，解锁入口为后续需求预留。"""
        fresh = self.next_frame()
        if fresh is not None:
            frame = fresh
        if self._is_locked(frame) == target:
            return False
        if not target and not self.ALLOW_UNLOCK:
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
        读取一次，读取失败才在 ``_scan_slot`` 里有界重试一次，不再依赖六维
        内容比较。
        """
        for frame in self.loop(timeout, raise_if_time_out=False):
            if frame is None or self.is_loading_screen(frame):
                continue
            grades, details = self._read_grade_info(frame)
            if grades is None:
                return None
            return frame, grades, details
        return None

    def _is_rare(self, frame) -> bool:
        """详情面板顶部图标行是否有奇特图标（异色/闪光/星彩任一）。"""
        return is_rare_from_pixels(self._box(_RARE_ICON_BOX).crop_frame(frame))

    def _scan_slot(
        self,
        column: int,
        row: int,
        requirement: dict[str, str],
        settle: float,
        unlock_enabled: bool = False,
        name_targets: list[str] | None = None,
    ) -> bool:
        x, y = column / 800, row / 450
        if self.click_relative(x, y) is False:
            return False
        self.sleep(settle)
        result = self._wait_detail(0.5)
        if result is None:
            # 详情可能尚未刷新完，至多重试一次点击+读取，不再空等数秒。
            if self.click_relative(x, y) is False:
                return False
            self.sleep(settle)
            result = self._wait_detail(0.5)
        if result is None:
            # 即使读取失败也记日志，避免某只奇波被静默跳过无从排查。
            self.log_info(f"奇波[{column},{row}] 六维读取失败，跳过。")
            return False
        frame, grades, details = result
        raw_text = " ".join(f"{stat}={grade}<{raw}>" for stat, (grade, raw) in details.items())
        rare = self._is_rare(frame)
        # 名字命中：读一次名字栏，按归一化后的子串匹配。
        name = self._read_name(frame) if name_targets else ""
        name_hit = name_matches(name, name_targets) if name_targets else False
        self.log_info(
            f"奇波[{column},{row}] {raw_text} 奇特={rare} 名字={name!r} 名字命中={name_hit}"
        )
        hit = matches_requirement(grades, requirement)
        self.log_info(
            f"奇波[{column},{row}] 判定等级={grades} 命中={hit} 奇特={rare} 名字命中={name_hit}"
        )

        # 名字命中优先：不论属性是否达标都上锁；已是锁定态则保持（_set_locked 会跳过）。
        # 名字命中的奇波永不进入解锁分支，即使是普通奇波、即使开启了解锁选项。
        if name_hit:
            self.log_info(f"奇波[{column},{row}] 名字命中，上锁并保持。")
            return self._set_locked(frame, True)
        # 奇特奇波防呆：单独闪光/单独异色/闪光星彩/闪光异色等全部组合，
        # 无论属性是否达标都强制上锁。游戏捕获时默认上锁，但筛选清理模式会
        # 解锁单独异色/星彩、用户也可能手动解锁；属性管理作为防呆把这些被
        # 解锁的特殊奇波重新锁上。已是锁定态时 _set_locked 内部判等会跳过，
        # 不会重复点击。奇特奇波永不进入下方解锁分支。
        if rare:
            if not hit:
                self.log_info(f"奇波[{column},{row}] 奇特奇波未达标，防呆上锁。")
            return self._set_locked(frame, True)
        # 普通奇波：达标即锁定；未达标且已双重确认则解锁。
        if hit:
            return self._set_locked(frame, True)
        if unlock_enabled:
            self.log_info(f"奇波[{column},{row}] 未达标且非奇特，执行解锁。")
            return self._set_locked(frame, False)
        return False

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
    def _is_flash(self, frame) -> bool:
        return flash_from_pixels(self._box(_FLASH_BOX).crop_frame(frame))

    def _ocr_click(self, key: str, frame) -> bool:
        """在当前帧的右侧面板内 OCR 查找按钮文字并点击其中心。"""
        boxes = self.ocr(
            box=self._box(_PANEL_BOX), frame=frame,
            match=_TEXT_PATTERNS[key], det=True,
        )
        if boxes:
            self.click(boxes[0])
            return True
        return False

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

    def _open_filter(self) -> bool:
        x, y = _FUNNEL_CLICK
        if self.click_relative(x / 800, y / 450) is False:
            return False
        self.sleep(0.6)
        # 面板滚动位置不固定：本次打开时筛选范围「所有小屋」可能被滚出视野
        # （实测第二次筛选后，面板停在「奇波资质/特殊奇波类型」那屏）。
        # 识别不到就一直向上滑面板，直到看见「所有小屋」并点击它：
        # 既确认面板已打开，也顺便把筛选范围设成「所有小屋」。
        return self._find_and_click("所有小屋", scroll_dir=3, max_scroll=12)

    def _filter_active(self) -> bool:
        """左下角是否显示「奇波筛选中」，确认筛选已生效。"""
        for _ in range(5):
            frame = self.next_frame()
            if frame is None:
                continue
            boxes = self.ocr(
                box=self._box((30, 400, 140, 432)), frame=frame,
                match=_TEXT_PATTERNS["筛选中"], det=True,
            )
            if boxes:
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
        """读详情栏名字；失败返回空串。用于判断点击后详情是否真的切换。"""
        if frame is None:
            return ""
        try:
            return self._read_name(frame)
        except Exception:
            return ""

    def _click_slot_until_detail_changes(
        self, column: int, row: int, previous_name: str, settle: float,
        accept_current: bool = False, require_change: bool = True,
    ) -> tuple[bool, object]:
        """点击一格并确认详情已切换到该奇波；点空气则在格内上下偏移重试。

        返回 ``(是否切换成功, 切换后的帧)``。滚动后格子位置会整体偏移，固定行
        坐标可能落在等级牌缝隙，点下去详情不刷新（旧实现据此对上一只重复操作）。
        这里以「详情名字是否变化」为准，配合格内多个候选 y 逐个尝试，直到名字
        真的变了才认为点中。

        ``accept_current`` 用于每屏第一格：进入筛选时详情面板往往已经显示第一只
        奇波，点它名字天然不变。旧逻辑会误判为点空气、连续偏移重试 8 次后返回
        False，把第一只整个跳过（用户反馈"反复点导致漏判第一只"）。置 True 时
        第一次点击只要读到有效名字就算点中，不再要求名字变化。

        ``require_change`` 用于进化模式（置 False）：同种奇波名字相同（多只
        「怯影之翼」「炎爆霸主」），点第二只时名字不变，若仍要求变化会被误判为
        点空气，触发 8 次上下偏移反复点击同一只。点击位置来自检测到的数字牌，
        本就落在该奇波卡片上，故进化模式只要读到有效名字即算点中，不要求变化。
        """
        # 候选 y：点击点及上下偏移（基准像素），覆盖立绘主体与数字牌。
        # 矮奇波立绘很小，数字牌紧邻其下方，因此向上偏移更可能命中卡片。
        offsets = (0, +6, -6, +12, -12, +18, -18, +24)
        for attempt, dy in enumerate(offsets):
            x, y = column / 800, (row + dy) / 450
            if self.click_relative(x, y) is False:
                continue
            self.sleep(settle)
            frame = self.next_frame()
            if frame is None or self.is_loading_screen(frame):
                continue
            name = self._read_detail_name(frame)
            # 进化模式：不要求名字变化，读到有效名字即算点中（只认第一次点击；
            # 名字为空时也在第一次就接受，避免对同种奇波反复偏移点击）。
            if not require_change and attempt == 0:
                return True, frame
            # 名字为空时退而求其次认为点中。
            if not name:
                return True, frame
            # 首格：详情已显示它，名字不变也算点中（只认第一次点击，不反复偏移）。
            if accept_current and attempt == 0:
                return True, frame
            # 其它格：名字变了 => 点中一只新的奇波。
            if name != previous_name:
                return True, frame
        return False, None

    def _scan_clean_screen(
        self, settle: float, seen: set[str] | None = None,
        scan_rows: int | None = None, stats: dict | None = None,
        protected_names: list[str] | None = None,
    ) -> int:
        """扫描当前可见网格：从实时帧检测数字牌 -> 逐只点击 -> 名字去重 -> 处理锁定。

        点击目标完全来自 ``detect_badge_centers`` 检测到的数字牌中心，而不是固定
        行坐标。这样下滑后网格整体平移、或最底行奇波较矮时，都能命中真实奇波；
        检测结果里没有的位置一律不点，避免"点空气"。每个位置点击后仍校验详情
        名字确实切换，失败时在该卡片的立绘/数字牌附近微调重试。
        ``seen`` 记录已处理名字，避免同一只在滚动/重试中被重复处理。

        ``scan_rows`` 为要扫描的最下面几行（None=全扫）。奇波从底部进入视野，
        每屏只扫最下 ``scan_rows`` 行即可覆盖新露出的行，避免每屏从头重扫。
        不再用跨屏行位移去重：实测一次滚动不足一整行，行相位错位会让位移匹配
        把新行误判为已扫而漏扫（用户反馈"半排露出时漏扫"的根因）。

        ``protected_names`` 为名字保护名单：命中的奇波强制上锁（即使原本解锁、
        即使是单独异色/星彩）。只在本屏第一格允许"详情已是该只"直接点中，
        避免进入筛选时第一只被反复偏移重试而漏判。

        ``stats`` 若传入，回填 ``detected``（本屏检测到的数字牌总数）与
        ``clicked``（本屏实际点击的名字数），供调用方判断本屏是否"找到奇波"。
        """
        if seen is None:
            seen = set()
        changed = 0
        screen = self.next_frame()
        if screen is None or self.is_loading_screen(screen):
            if stats is not None:
                stats.update(detected=0, clicked=0)
            return 0
        previous_name = self._read_detail_name(screen)
        centers = detect_badge_centers(screen)
        to_click = bottom_row_centers(centers, scan_rows)
        self.log_info(
            self.tr("本屏检测到 {count} 个奇波数字牌，扫描最下 {scan} 个。").format(
                count=len(centers), scan=len(to_click))
        )
        clicked = 0
        for index, (column, badge_y) in enumerate(to_click):
            # 点击点落在数字牌上方（立绘/底座），属同一张可点击的奇波卡片。
            click_y = badge_y - _BADGE_CLICK_UP
            ok, frame = self._click_slot_until_detail_changes(
                column, click_y, previous_name, settle,
                accept_current=(index == 0),
            )
            if not ok or frame is None:
                self.log_info(self.tr("数字牌[{column},{row}] 点击后详情未切换，跳过。").format(
                    column=round(column), row=round(badge_y)))
                continue
            name = self._read_detail_name(frame)
            if name:
                if name in seen:
                    continue
                seen.add(name)
            previous_name = name or previous_name
            clicked += 1

            # 名字保护名单：命中则强制上锁（即使单独异色/星彩也不解锁）。
            # 这样名单里的奇波用起来就是"锁定"语义：原本解锁的会被锁上，
            # 原本已锁的保持不变（_set_locked 内部判等不会重复点击）。
            if name and protected_names and name_matches(name, protected_names):
                locked = self._set_locked(frame, True)
                if locked:
                    changed += 1
                self.log_info(
                    self.tr("奇波[{column},{row}] {name} 在名字保护名单中，已上锁。").format(
                        column=round(column), row=round(badge_y), name=name)
                )
                continue

            flash = self._is_flash(frame)
            # 闪光异色/星彩 -> 保留锁定；单独异色/星彩 -> 解锁。
            if self._set_locked(frame, flash):
                changed += 1
                kind = self.tr("闪光") if flash else self.tr("单独")
                self.log_info(
                    self.tr("奇波[{column},{row}] {name} {kind} -> {action}").format(
                        column=round(column), row=round(badge_y), name=name, kind=kind,
                        action=self.tr("锁定") if flash else self.tr("解锁"),
                    )
                )
        if stats is not None:
            stats.update(detected=len(centers), clicked=clicked)
        return changed

    def _clean_type(
        self, type_name: str, settle: float,
        protected_names: list[str] | None = None,
    ) -> int:
        """对单一特殊类型执行：筛选 -> 逐格解锁单独/保留闪光 -> 下滑到底。

        ``protected_names`` 命中名字的奇波跳过解锁，保留原锁定状态。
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
            # 确认按钮在面板底部固定位置。
            if not self._find_and_click("确认", scroll_dir=0, max_scroll=0):
                return 0
            self.sleep(1.0)
            if not self._filter_active():
                self.log_info(self.tr("筛选未生效，跳过该类型。"))
                return 0

            total = 0
            # 跨屏共享已处理名字：同一只在滚动/重试中只处理一次，不重复解锁。
            seen: set[str] = set()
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
                    settle, seen, None if first else 2,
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
            self.log_info(
                self.tr("请先开启「解锁单独异色/星彩」并勾选风险确认后再运行。")
            )
            return
        self.log_info(
            self.tr("【警告】将解锁单独异色/星彩，并自动上锁闪光异色/星彩！")
        )
        filter_type = self.config_str(FILTER_TYPE_KEY, "异色")
        # 「异色和星彩」是两个具体类型的组合，必须展开成 ("异色","星彩") 分别筛选。
        # 旧实现把 FILTER_TYPES（含组合选项本身）整体拿来跑，第三个 "异色和星彩"
        # 不是有效的筛选按钮，会在 _TEXT_PATTERNS 里 KeyError 崩溃。
        if filter_type == BOTH_TYPES:
            types = ("异色", "星彩")
        else:
            types = (filter_type,)
        settle = self.config_float("_识别等待(秒)", 0.35)
        # 名字保护名单：命中的奇波强制上锁（即使是单独异色/星彩，原本解锁的也锁上）。
        protected_names = parse_name_targets(self.config_str(FILTER_NAME_KEY, ""))
        self.log_info(self.tr("奇波筛选清理 类型={types}").format(types=types))
        if protected_names:
            self.log_info(self.tr("名字保护名单：{names}").format(names="、".join(protected_names)))
        if not self._try_enter_hut():
            raise WaitFailedException(
                self.tr("未能进入奇波小屋界面，请手动打开该界面后重试。")
            )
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
    def _evo_wait_animation(self, settle: float) -> None:
        """等进化动画播完，逐屏点击结果页的「点击继续」直到回到详情界面。

        不主动跳过动画（不同奇波动画颜色/时长各异，跳过可能误触）。实机确认流程：
        点确认 → 满屏高饱和进化过场 → 结果页(能力变化) → 战力页 → 详情界面，
        结果页与战力页底部都有「点击继续」。每屏都用整帧 OCR 确认该文字再点，
        文字消失即停，绝不盲点（否则会误触小屋设置等按钮）。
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
        x, y = _EVO_CONTINUE_CLICK
        for _ in range(12):
            frame = self.next_frame()
            if frame is None or self.is_loading_screen(frame):
                self.sleep(0.2)
                continue
            try:
                texts = self.ocr(frame=frame, det=True)
                has_continue = any(
                    any(word in item.name for word in _EVO_CONTINUE_TEXTS)
                    for item in texts
                )
            except Exception:
                has_continue = False
            if has_continue:
                self.click_relative(x / 800, y / 450)
                self.sleep(settle)
                continue
            # 没有「点击继续」：若仍在满屏动画（可能过渡帧），再等一轮；否则视为回到详情。
            if seen_anim and evolution_animation_active(frame):
                self.sleep(0.2)
                continue
            # 文字与动画都消失，但详情面板可能还在加载/刷新（图标状态未稳定）。
            # 等到读到有效详情名字再返回，避免二次复查在过渡帧上误判图标不可进化。
            if self._read_detail_name(frame):
                break
            self.sleep(0.2)
        # 收尾：等详情稳定（最多 ~2s），保证调用方取到的帧是稳定详情面板。
        for _ in range(10):
            f = self.next_frame()
            if f is not None and not self.is_loading_screen(f) and self._read_detail_name(f):
                break
            self.sleep(0.2)

    def _evo_confirm_dialog(self, settle: float) -> bool:
        """点击进化图标准备后，等待「奇波成长」确认框并点确认。返回是否确认成功。

        弹窗出现前有一小段延迟；用 OCR 读标题确认弹窗真的出现，避免误点到详情。
        实机踩坑：ONNX 检测模型对「只圈弹窗」的小裁剪图识别会返回空，必须用足够大的
        区域（上半屏）才能稳定读到「奇波成长」。若在有限等待内没等到弹窗，返回 False。
        """
        x1, y1, x2, y2 = _EVO_DIALOG_OCR_X
        for _ in range(12):
            frame = self.next_frame()
            if frame is None or self.is_loading_screen(frame):
                self.sleep(0.15)
                continue
            try:
                texts = self.ocr(x=x1, y=y1, to_x=x2, to_y=y2, frame=frame, det=True)
                title = "".join(item.name for item in texts)
            except Exception:
                title = ""
            # 标题「奇波成长」或正文「确认要继续」任一命中即认定弹窗出现。
            if _EVO_DIALOG_TITLE in title or "确认要继续" in title:
                x, y = _EVO_CONFIRM_CLICK
                self.click_relative(x / 800, y / 450)
                self.sleep(settle)
                return True
            self.sleep(0.15)
        return False

    def _evolve_detail(self, settle: float) -> int:
        """当前已在某只奇波详情：反复进化到不可进化为止，返回进化次数。

        「部分奇波可进化两次」：完成一次进化、动画结束后回到详情，重新检测
        进化图标；只要仍可进化就再点一次，直到图标变为灰白火焰（不可进化）。
        判定完全依赖详情面板的进化图标（实时画面），不依赖任何网格红点颜色。
        """
        count = 0
        # 每次循环开头都重新取帧判定图标，保证二次进化复查用实时画面。
        for _ in range(4):  # 最多 4 次进化（正常 1-2 次），防止异常死循环
            frame = self.next_frame()
            if frame is None or self.is_loading_screen(frame):
                break
            if not evolve_icon_available(frame):
                break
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
            count += 1
            self._evo_wait_animation(settle)
        return count

    def _scan_evolve_screen(self, settle: float) -> int:
        """扫描当前页所有奇波（按数字牌），逐个点开详情，可进化则进化。

        不再依赖网格「红点」颜色：实测红点检测既会漏（感叹号被白色高光切成多块、
        面积不一），又会误检（火系奇波立绘的橙红火焰与红点相近）。改用数字牌定位
        每一只奇波，逐个点开后看详情面板的进化图标判定——这是 100% 可靠的判据，
        因为「没奇波就没数字牌」「可进化才有棕圆+青黄闪电图标」，且不受立绘颜色影响。

        返回本页完成的进化次数。进化不改变奇波位置，故每页扫一次即可。
        """
        screen = self.next_frame()
        if screen is None or self.is_loading_screen(screen):
            return 0
        centers = detect_badge_centers(screen)
        self.log_info(self.tr("本页检测到 {count} 个奇波，逐个检查进化图标。").format(
            count=len(centers)))
        changed = 0
        previous_name = self._read_detail_name(screen)
        for index, (column, badge_y) in enumerate(centers):
            click_y = badge_y - _BADGE_CLICK_UP
            ok, frame = self._click_slot_until_detail_changes(
                column, click_y, previous_name, settle,
                accept_current=(index == 0), require_change=False,
            )
            if not ok or frame is None:
                continue
            previous_name = self._read_detail_name(frame) or previous_name
            # 不要求名字变化后，进化图标是"是否点中可进化奇波"的唯一判据：
            # 进化后该图标变灰白，重复点同一只也只会处理一次（天然去重）。
            if not evolve_icon_available(frame):
                continue
            name = self._read_detail_name(frame)
            self.log_info(self.tr("发现可进化奇波：{name}。").format(name=name or "?"))
            changed += self._evolve_detail(settle)
            # 进化动画结束后等详情稳定，避免残留过渡帧影响下一格判定。
            self._wait_grid_settled()
        return changed

    def _run_evolve(self) -> None:
        """奇波进化：双重确认 -> 进小屋 -> 逐页遍历所有奇波详情判定并进化。"""
        if not (
            self.config_int(EVOLVE_ENABLE_KEY, 0)
            and self.config_int(EVOLVE_CONFIRM_KEY, 0)
        ):
            self.log_info(
                self.tr("请先开启「执行奇波进化」并勾选进化不可逆风险确认后再运行。")
            )
            return
        self.log_info(
            self.tr("【警告】奇波进化不可逆！将逐只检查所有奇波并进化所有可进化者。")
        )
        if not self._try_enter_hut():
            raise WaitFailedException(
                self.tr("未能进入奇波小屋界面，请手动打开该界面后重试。")
            )
        settle = self.config_float("_识别等待(秒)", 0.35)
        total = 0
        for page in range(_EVO_MAX_PAGES):
            self._wait_grid_settled()
            frame = self.next_frame()
            if frame is None or self.is_loading_screen(frame):
                break
            # 进化不改变奇波位置，每页扫一次即可。
            page_changed = self._scan_evolve_screen(settle)
            total += page_changed
            self.log_info(self.tr("第 {page} 页完成 {count} 次进化。").format(
                page=page + 1, count=page_changed))
            # 翻到下一页小屋；没有下一页则停止。
            before = self._grid_frame()
            nx, ny = _EVO_NEXT_PAGE_CLICK
            self.click_relative(nx / 800, ny / 450)
            self.sleep(settle)
            after = self._grid_frame()
            if not grid_changed(before, after):
                self.log_info(self.tr("已到最后一页，停止翻页。"))
                break
        self.log_info(self.tr("进化结束，共完成 {count} 次进化。").format(count=total))
        self.info_set(self.tr("已进化次数"), str(total))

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
        unlock_enabled = bool(
            self.config_int("⚠️解锁未达标奇波", 0)
            and self.config_int("⚠️我已了解解锁风险", 0)
        )
        self.log_info(
            f"奇波管理 规则={requirement} 页数={max_page} 名字目标={name_targets}"
        )
        if unlock_enabled:
            self.log_info(
                self.tr(
                    "【警告】已开启解锁：未达标的普通奇波将被解锁（奇特奇波与手动锁定除外）！"
                )
            )

        # 若在主界面等其它界面启动，自动尝试进入奇波小屋（P -> Alt+图标）。
        if not self._try_enter_hut():
            raise WaitFailedException(
                self.tr("未能进入奇波小屋界面，请手动打开该界面后重试。")
            )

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
        page = start
        while page <= max_page:
            self.log_info(f"开始扫描第 {page} 页")
            for row in _GRID_ROWS:
                for column in _GRID_COLUMNS:
                    if self._scan_slot(
                        column, row, requirement, settle, unlock_enabled, name_targets
                    ):
                        locked += 1
            if page >= max_page:
                break
            if not self._goto_next_page(page + 1):
                self.log_info(
                    self.tr("未能从第 {page} 页翻到下一页，提前结束扫描。").format(page=page)
                )
                break
            page += 1
        self.info_set(self.tr("已锁定奇波"), str(locked))
