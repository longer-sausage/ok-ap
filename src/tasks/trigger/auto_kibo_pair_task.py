"""奇波好伙伴（连连看式）自动消除，作为「自动小游戏」的第四个玩法。

策略是「先算完，再一口气点完」：
    进盘时截一帧 → 一次性排出整局的消除顺序（边算边模拟移除）
    → 按顺序连续点击，中途只在每 N 对复核一次 → 复核不过才重读画面重排。

这样每局只需要 5~8 帧截图（原来每对都要一帧），点击也不再走
「移动鼠标—点击—还原鼠标」那条慢路径（单次要多睡 1 秒），
所以一局 26 对从 80 秒级压到 10 秒级。计时是正计时且会超时，这很关键。

无解时才算「重置」——注意它是**新开一局**（换整张牌面），不是刷新同一张盘；
点之前一定先存一张截图到 logs/kibo_shots，留给人排查。连续识别不出可配对
图案就停手，避免空转。

和另外三个玩法一样，本类只做玩法实现，检测/调度由 AutoMinigameTask 统一负责。
"""

import contextlib
import random
import time
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from src.image.kibo_pair_detector import KiboPairDetector
from src.image.kibo_pair_solver import pairable_types, plan_all, type_counts
from src.interaction.child_session import is_child_session_window

if TYPE_CHECKING:
    import threading

    from src.core.base_game_task import BaseGameTask

    class _MinigameBase(BaseGameTask):
        _key_lock: threading.RLock
        _stalled_frame: tuple[int | None, np.ndarray] | None

        def _can_input(self, hwnd: int | None) -> bool: ...
else:
    _MinigameBase = object

# 重复点同一对的容忍次数：超过就认为这一对识别错了，拉黑换下一对
PAIR_RETRY_LIMIT = 2


class KiboPairGameplayMixin(_MinigameBase):
    """奇波好伙伴：按连连看规则消牌。"""

    def _init_kibo_pair(self):
        self.default_config.update(
            {
                # 同一对里两张牌的点击间隔（毫秒）。实测 120~260 偏快：两张牌几乎
                # 同一瞬间落下，游戏偶尔只认后一张，或者把上一对的消除动画打断。
                "_两击间隔下限(毫秒)": 250,
                "_两击间隔上限(毫秒)": 600,
                # 一对点完到下一对之间再随机停一下（毫秒）：完全均匀的节奏看着像
                # 机器，也容易压在消除动画上；这两段合起来约 0.6~1.1 秒一对。
                "_对间停顿下限(毫秒)": 180,
                "_对间停顿上限(毫秒)": 450,
                # 一对点完等消除落定的最短时间（秒）
                "_消除确认时长(秒)": 0.12,
                # 连续点几对复核一次画面（越小越稳、越大越快）
                "_校验间隔(对)": 5,
                # 一次最多排多少对（0 = 整局一次算完）
                "_一次规划上限(对)": 0,
                # 后台投消息点击：不移动系统光标。实测这游戏不认 WM_LBUTTONDOWN
                # （点了没反应），所以默认关；留着开关给以后别的玩法用。
                "_后台点击": False,
                # 用原生鼠标（SetCursorPos + mouse_event，约 30ms/次）而不是框架的
                # click_at（每次点击前后各固定等 0.5 秒）。关掉就完全走统一输入层。
                "_原生点击": True,
                "_点击按下时长(毫秒)": 8,
                # 真实鼠标点击时，挪到目标后等多久再按下（毫秒）
                "_鼠标移动等待(毫秒)": 25,
                # 判定「后台点击不生效」需要连续几批全没消（1 批可能是动画/卡顿）
                "_降级确认批次": 2,
                # 每次截图前把真实光标挪出棋盘：鼠标压在牌上时游戏会把那张牌
                # 换成淡青高亮，图案跟着偏色，识别最容易在这张牌上失手
                "_移开鼠标": True,
                # 挪开后等多久再截（毫秒）：高亮有淡出过渡，挪完立刻截会拍到残影
                "_移开鼠标等待(毫秒)": 150,
                # 一帧里有认不出的格子时，最多再截几帧取认得最全的那张（0 = 不重截）
                "_未知重读次数": 3,
                "_未知重读间隔(秒)": 0.15,
                # 未知格占到这么多就认为这帧没参考价值：不拿它排计划，等画面稳定
                "_未知容忍比例": 0.35,
                # 这一帧排不出对时，等游戏自己重排卡片、重新截图算几次。
                # 游戏在「盘上已经没有能配对的图」时会自动打乱卡片位置，
                # 所以「一开始算不出计划」不等于识别失效 —— 先等重排再算一次。
                # 只等有限轮：等满仍没重排，说明盘上其实有对、是我们认错了，
                # 交回原来的 no_pair / suspect / dead_end 判定，不会无限耗下去。
                # 6 轮是因为「重排落定」要连续两帧读到同一个新盘面才认，
                # 中间隔着重排动画，轮数少了会一直拍到卡片滑到一半的画面。
                "_无解重读次数": 6,
                "_无解重读间隔(秒)": 0.4,
                # 图案匹配阈值与「最佳/次佳」需要拉开的差距，低于此判为不认识
                "_识别阈值": 0.55,
                "_识别领先幅度": 0.04,
                "_同型模板合并阈值": 0.30,
                # 认不准时在格心周围再扫几像素（0 = 不扫）。
                # 卡面图案不严格居中，1~2px 偏差就能让分数从 0.78 掉到 0.50，
                # 于是那张牌整局都是 `?`（「剩两张一样的牌却有一张不点」）。
                "_识别扫描半径": 2,
                # 盘上只剩这么多张时改成「一对一对」重读再点：残局时游戏会把
                # 剩下的牌挪到一起（实测会挤成 2x2），一次性排好的坐标可能已经作废。
                "_末段重读张数": 8,
                # 只剩 2 张时直接连：牌是成对出现的，这两张必然同图案，
                # 哪怕有一张没认出来也不该把整局晾在这儿。0 = 关。
                "_末段直连": True,
                # 无解时点「重置」的上限，防止识别失效后无限重开。
                # 「重置」= 新开一局（整张牌面换新），不是刷新当前盘，用起来要有度。
                "_最大重置次数": 5,
                # 点重置前先存一张截图；点完再看几帧，确认新局真的起来了
                "_重置截图": True,
                # 所有诊断截图的总开关：关掉之后任何路径都不落盘（认不全、
                # 可疑、无解、重置前后都存），公用机器上不想留画面时用。
                "_诊断截图": True,
                # 「重置」后等新盘面出现的上限（秒）：新开一局有开局动画
                "_重开等待(秒)": 10.0,
                "_奇波时长上限(秒)": 300.0,
                # 是否允许沿棋盘最外一圈绕行（多数连连看允许，实测不通过就关掉）
                "_允许绕外圈": True,
                # 底板网格行列数（随关卡变化时改这里）
                "_棋盘列数": 10,
                "_棋盘行数": 8,
                # 「重置」按钮所在比例位置（1920x1080 实测 1577,530）
                "_重置按钮X": 0.821,
                "_重置按钮Y": 0.491,
                # 截图存档目录；空 = <项目根>/logs/kibo_shots（不跟 screenshots/ 走，
                # 那边会按体积/天数自动清理）
                "_调试截图目录": "",
                "画调试框": True,
            }
        )
        self._kibo_detector = None
        self._kibo_board = None
        # 本局有没有「后台点击确实生效」的记录：用来判断投消息的通道能不能用
        self._kibo_click_ok = False
        # 本局是否用后台点击。None = 还没判定，按配置走。
        # 注意别写回 self.config：那会被框架存进 json，一局误判就永久变慢。
        self._kibo_bg_click = None
        # 连续几批全没消（用来确认后台点击真的不生效，而不是动画拖住了）
        self._kibo_bg_miss = 0
        # 开跑时被我们挪走的光标：((原屏幕坐标), (挪到的客户区坐标))
        self._kibo_parked = None
        # 本局自适应出来的消除确认时长；None = 用配置值。
        # 同样别写 config：一局「点太快」就把全局间隔调大，之后每局都慢。
        self._kibo_settle = None
        # 界面文字确认的节流缓存：(monotonic 时间戳, 结果)。
        # 几何判据每帧轮询，OCR 是模型推理（几十毫秒），不能每帧跑。
        self._kibo_ocr_cache = None
        self._kibo_confirm_ttl = 0.4
        # 「认得最全的那一帧」的原始画面：认不全停手时原样存档，
        # 否则只有一行日志，事后根本分不清是「图案没模板」还是「这帧被遮了」。
        self._kibo_last_frame = None
        # 「停下等人工确认」的停机态。不能只靠 AutoMinigameTask 的像素比较兜着：
        # 局内倒计时每帧都在变，画面永远「和上次不一样」，同一个死局会被
        # 反复重新进入，resets 跟着清零 —— 5 次上限根本拦不住。只在用户
        # 重新启用任务（_session_generation 变了）之后失效。
        self._kibo_halt = False
        self._kibo_halt_gen = 0
        # 本局已到时长上限的停机态：{"gen": 会话代次, "count": 超时时盘上张数}。
        # AutoMinigameTask 只靠像素比较判断「画面变了没有」，而局内倒计时每帧
        # 都在变，于是超时后会被反复重新进入，每进一次就重建一份 300 秒、
        # 把重置次数清零 —— 时长上限等于不存在。这里记下来，直到用户重新
        # 启用任务、或确认进了新一局才失效。
        self._kibo_timeout = None
        # 子会话（云游戏等）的窗口 id 只是远端标识，官方 `child_session_window_id`
        # 明写「不能传给宿主 Win32 API」；这类会话一律走统一输入层的 click_at。
        self._kibo_native_ok = True
        # 上次等重排时「看到变了但一直没读到稳定帧」：这种情况下盘面不可信，
        # 不能拿去判无解，更不能据此重置。
        self._kibo_reshuffle_unstable = False

    # ── 懒加载与采样 ────────────────────────────────────────

    def _kibo(self) -> KiboPairDetector:
        if self._kibo_detector is None:
            self._kibo_detector = KiboPairDetector(
                threshold=float(self.config.get("_识别阈值", 0.55)),
                margin=float(self.config.get("_识别领先幅度", 0.04)),
                merge=float(self.config.get("_同型模板合并阈值", 0.30)),
                cols=int(self.config.get("_棋盘列数", 10)),
                rows=int(self.config.get("_棋盘行数", 8)),
                sweep=int(self.config.get("_识别扫描半径", 2)),
            )
            self.log_info(
                f"奇波好伙伴：载入 {len(self._kibo_detector.templates)} 种图案模板，"
                f"{len(self._kibo_detector.groups)} 类图案"
            )
        return self._kibo_detector

    def _kibo_pair_sample(self, frame):
        """卡帧判定用的采样：缩到 1/8，只看整体布局有没有变。"""
        return frame[::8, ::8, :3]

    def _kibo_visible(self, frame):
        """画面里是否正摆着一副牌（AutoMinigameTask.run 的入口判定）。

        几何判据之外还要过界面文字确认：只看几何会把「编辑网格」界面的
        石台群当成底板，误报在局内（详见 `_kibo_text_confirm`）。
        """
        if frame is None or not self._kibo().is_active(frame):
            return False
        return self._kibo_text_confirm()

    # ── 界面文字确认 ────────────────────────────────────────

    def _kibo_text_confirm(self):
        """几何判据通过后，再看一眼界面文字，确认真的在连连看里。

        背景（2026-12-09 实测误判）：「编辑网格」界面的石台群是暖色大块，
        被 _find_panel 当成假底板 → is_active 误报 True → 进玩法读出 0 张
        → 「盘面已清空」→ 主循环 1~2 秒一轮地刷通知，根本停不下来。
        真界面上左上「奇波好伙伴」标题、右下「剩余奇波」标签 OCR 置信度
        1.0；误判界面两个区域都无识别结果（PP-OCRv6 离线实测）。

        结果节流 _kibo_confirm_ttl 秒：主循环每 0.1s 轮询几何判据，命中
        误判界面时不能每帧都烧一次 OCR。OCR 异常按「在局内」放行
        （fail-open）：引擎故障不该把功能整个弄死，代价只是退回旧行为，
        warning 日志可见。
        """
        now = time.monotonic()
        cached = self._kibo_ocr_cache
        if cached is not None and now - cached[0] < self._kibo_confirm_ttl:
            return cached[1]
        try:
            # OCR 文本走 `assets/lang/kibo_pair.json`：各语言客户端的标题不一样，
            # 而且**脚本语言可以不是游戏语言**（界面简中、客户端英文很常见）。
            # 只取当前 locale 的 pattern 时，「奇波」永远命中不了 "Kibo Friends"，
            # 于是几何判据通过、文字确认却一直失败，玩法根本不启动。
            # matchers_for_all_locales 给出同一条目在所有已收录语言下的写法。
            module = self.lang.kibo_pair
            collect = getattr(module, "matchers_for_all_locales", None)
            anchor = collect("title") if callable(collect) else None
            if not anchor:
                # 老版本语言层没有跨语言接口，退回当前 locale 的单条 pattern
                single = getattr(module, "title", None)
                anchor = [single] if single else []
            if not anchor:
                # 没有锚点就别调 OCR：match=None 等于「不筛文字」，任何界面都会
                # 被判成在局内，比误判成「不在局内」更糟。退回几何判据。
                self.log_warning("奇波好伙伴：语言包缺少界面文字锚点，跳过文字确认（按几何判据处理）")
                ok = True
            else:
                # 左上标题与右下「剩余奇波」标签都含玩法名，两个区域命中任一即可
                hit = self.ocr(x=0.005, y=0.005, to_x=0.18, to_y=0.09, match=anchor) or self.ocr(
                    x=0.75, y=0.78, to_x=0.97, to_y=0.95, match=anchor
                )
                ok = bool(hit)
        except Exception as e:
            self.log_warning(f"奇波好伙伴：界面文字确认失败，按在局内处理（{e}）")
            ok = True
        self._kibo_ocr_cache = (now, ok)
        if not ok:
            self.log_debug("奇波好伙伴：几何判据通过但界面文字没命中，忽略本帧（疑似编辑网格等其它界面）")
        return ok

    # ── 主流程 ──────────────────────────────────────────────

    def _kibo_halted(self):
        """上一轮是否已经「停下等人工确认」。是就整局跳过。

        用户重新启用任务会走 `disable()`，那里的 `_session_generation` +1
        让停机态自动作废 —— 不需要额外的「恢复」入口。
        """
        if not self._kibo_halt:
            return False
        if int(getattr(self, "_session_generation", 0)) != self._kibo_halt_gen:
            self._kibo_halt = False
            return False
        return True

    def _kibo_stop(self):
        """记下「停下等人工确认」：下一次 run 不再进同一局。

        只写实例状态，不写 config —— 停机是本次会话的事，不该污染用户设置。
        """
        self._kibo_halt = True
        self._kibo_halt_gen = int(getattr(self, "_session_generation", 0))

    def _kibo_timeout_blocked(self, hwnd):
        """上一轮是否因时长上限停的。是就跳过同一局。

        恢复条件两条：
        - 用户重新启用任务（`_session_generation` 变了）；
        - 确认进了新一局：同一局只会越消越少，读到比超时时**更多**的牌，
          只可能是整张牌面换新了（玩家自己点了重来也一样）。

        代价是超时后每次轮询多读一帧，但这只在超时标记存在时发生。
        """
        state = self._kibo_timeout
        if state is None:
            return False
        if int(getattr(self, "_session_generation", 0)) != state["gen"]:
            self._kibo_timeout = None
            return False
        frame = self.next_frame()
        board = self._kibo().read(frame) if frame is not None else None
        if board is not None and board.count > state["count"]:
            self.log_info(f"奇波好伙伴：检测到新一局（{state['count']}→{board.count} 张），重新开始")
            self._kibo_timeout = None
            return False
        return True

    def _play_kibo_pair(self, hwnd):
        # 界面文字确认放最前：没命中就直接退出，误判界面连模板都不加载、
        # 状态栏不闪「正在消奇波」、也不进读盘循环。
        if not self._kibo_text_confirm():
            return
        if self._kibo_halted():
            return
        if self._kibo_timeout_blocked(hwnd):
            return
        # 子会话的原生注入要另算：此时 hwnd 是远端编号，拿它做 ClientToScreen
        # 会得到错误的屏幕坐标，mouse_event 打进的是本机桌面。
        self._kibo_native_ok = not is_child_session_window(getattr(self, "hwnd", None))
        budget = float(self.config.get("_奇波时长上限(秒)", 300.0))
        deadline = self.active_time() + budget
        max_resets = int(self.config.get("_最大重置次数", 5))
        padding = 1 if self.config.get("_允许绕外圈", True) else 0
        limit = int(self.config.get("_一次规划上限(对)", 0))

        blocked = set()  # 复核失败到达上限的「对」，后续跳过
        failed = {}  # 复核失败次数
        resets = 0
        stall = 0  # 连着几轮「计划跑完却一张没少」
        blurry = 0  # 连着几轮「认得太少，不敢点」
        # 每局重新试一次后台点击：上一局不通不代表这一局不通
        self._kibo_bg_click = None
        self._kibo_bg_miss = 0
        self._kibo_click_ok = False
        self._kibo_settle = None
        self._kibo_last_tries = 0  # 「只剩两张直接连」试了几次
        self.info_set("current task", self.tr("正在消奇波"))
        last_board = None  # 供循环自然结束（超时）时判断盘上还有没有牌
        try:
            # 整局主循环交给 self.loop 控时：按活跃时间算（任务暂停期间不计），
            # 超时后正常退出而不是抛异常，循环体自己取帧（yield_frame=False）。
            for _ in self.loop(time_out=budget, yield_frame=False, raise_if_time_out=False):
                if not self._can_input(hwnd):
                    return
                board = self._kibo_read(hwnd)
                if board is None:
                    # 连底板都看不到，多半已经退出玩法
                    self.log_info("奇波好伙伴：看不到盘面，结束")
                    break
                last_board = board
                if board.count == 0:
                    self.log_info("奇波好伙伴：盘面已清空", notify=True)
                    break

                # 认得太少：多半是刚消完牌、整盘还在放消除动画/闪光，
                # 这时候硬点会用一张残缺的盘面乱点。等画面稳定再排。
                # 只剩 2 张时不看这个比例：1/2 = 50% 必然超线，
                # 而这两张按规则就是一对，交给下面的「末段直连」处理。
                usable, unknown = self._kibo_board_usable(board)
                if not usable:
                    blurry += 1
                    if blurry >= 5:
                        self.log_info(
                            f"奇波好伙伴：连续 {blurry} 帧认不全（未知 {unknown}/{board.count} 张），"
                            f"停下等人工确认｜残留 {self._kibo_dump(board)}",
                            notify=True,
                        )
                        # 存下真正认不全的那一帧（原图 + 标注件）：
                        # 只看日志没法判断是「图案没模板」还是「画面被遮/糊了」。
                        self._kibo_shot("unknown", board, hwnd, frame=self._kibo_last_frame)
                        self._kibo_stop()
                        break
                    self.sleep(0.25)
                    continue
                blurry = 0

                # 只剩 2 张：不管认没认出来，这两张按规则就是一对，直接连
                if self._kibo_last_pair(hwnd, board):
                    self.sleep(max(0.0, float(self.config.get("_消除确认时长(秒)", 0.12))))
                    continue

                bounds = board.bounds(padding)
                # 残局（牌少）时一对一对来：游戏会把剩下的牌挪到一起，
                # 一次排好几对的坐标很可能在点第二对时已经失效。
                planning = limit
                last_n = int(self.config.get("_末段重读张数", 8))
                if planning <= 0 and last_n > 0 and board.count <= last_n:
                    planning = 1
                plan, left = plan_all(board.cells, bounds, blocked, limit=planning)
                self._kibo_board = board

                if not plan:
                    # 游戏在「盘上已经没有能配对的图」时会自动重排卡片位置，
                    # 所以先等它重排、重新截图算一次，别一排不出对就当识别失效停手。
                    reread = self._kibo_wait_reshuffle(
                        hwnd,
                        board,
                        blocked,
                        planning,
                        padding,
                    )
                    if reread is not None:
                        # 重排后的读数一样要过质量门：「连续两帧一致」只证明两次
                        # 读得一样，不证明认得全 —— 整盘被动画冲淡时两帧也会一致。
                        # 同一帧如果由主循环直接读到，会先在帧首被拦下去重读。
                        reread_ok, unknown = self._kibo_board_usable(reread)
                        if not reread_ok:
                            self.log_info(f"奇波好伙伴：重排后的盘面认不全（未知 {unknown}/{reread.count}），先不排")
                            self.sleep(0.3)
                            continue
                        # 卡片挪过位置了：blocked/failed 是按格子坐标记的，
                        # 旧格子上现在摆的是别的牌，全部作废
                        blocked.clear()
                        failed.clear()
                        board = reread
                        self._kibo_board = board
                        bounds = board.bounds(padding)
                        plan, left = plan_all(board.cells, bounds, blocked, limit=planning)
                        if plan:
                            self.log_info(
                                f"奇波好伙伴：盘面被游戏重排，重新截图后排出 {len(plan)} 对"
                                f"（剩 {board.count} 张，排不完 {len(left)} 张）"
                            )

                if not plan:
                    # 等重排时看到画面在变、却一直没读到「连续两帧一致」的稳定盘：
                    # 这种帧拿去判 no_pair/suspect/dead_end 都是在赌，赌输就是误重置。
                    if self._kibo_reshuffle_unstable:
                        shot = self._kibo_shot("reshuffle", board, hwnd)
                        self.log_info(
                            "奇波好伙伴：重排一直在动、等不到稳定盘面，先停下"
                            f"｜截图 {shot}｜残留 {self._kibo_dump(board)}",
                            notify=True,
                        )
                        self._kibo_stop()
                        break
                    # 计划为空 ≠ 盘上无解：blocked 里记的是「复核两次都没消」的配对，
                    # 而没消的常见原因是点击没生效，不是牌连不上。判死局/重置前
                    # 必须不带黑名单再看一眼，否则等于把一局好牌当死局扔掉，
                    # 顺手还把一个「点击通道坏了」误诊成「识别失效」。
                    unblocked, _ = plan_all(board.cells, bounds, set(), limit=planning)
                    if unblocked:
                        if self._kibo_switch_backend():
                            blocked.clear()
                            failed.clear()
                            stall = 0
                            self.log_info(
                                f"奇波好伙伴：不加黑名单还能排出 {len(unblocked)} 对，"
                                "说明是后台点击没生效，本局改用真实鼠标重试（不重置）"
                            )
                            continue
                        shot = self._kibo_shot("blocked_only", board, hwnd)
                        self.log_info(
                            "奇波好伙伴：不加黑名单还能排出配对，但输入通道已经换过，"
                            f"停下等人工确认｜截图 {shot}｜残留 {self._kibo_dump(board)}",
                            notify=True,
                        )
                        self._kibo_stop()
                        break
                    # 排不出任何一对，分三种情形处理，别一律点重置
                    verdict = self._kibo_dead_verdict(board)
                    if verdict == "no_pair":
                        shot = self._kibo_shot("no_pair", board, hwnd)
                        self.log_info(
                            "奇波好伙伴：盘面上没有可配对的图案，疑似识别失效，先停下"
                            f"｜残留 {self._kibo_dump(board)}｜截图 {shot}",
                            notify=True,
                        )
                        self._kibo_stop()
                        break
                    if verdict == "suspect":
                        # 牌是成对出现的，某一类剩奇数张 → 一定是有张牌认错或没认出。
                        # 这时候点「重置」会把一张本来能解的盘面丢掉，所以先停手。
                        shot = self._kibo_shot("suspect", board, hwnd)
                        self.log_info(
                            f"奇波好伙伴：排不出对，可疑（{self._kibo_suspect_hint(board)}），"
                            f"多半是认错了牌，这次不重置"
                            f"｜截图 {shot}｜残留 {self._kibo_dump(board)}",
                            notify=True,
                        )
                        self._kibo_stop()
                        break
                    if resets >= max_resets:
                        shot = self._kibo_shot("dead_end", board, hwnd)
                        self.log_info(
                            f"奇波好伙伴：已重开 {resets} 次仍无解，停下等人工确认"
                            f"｜截图 {shot}｜残留 {self._kibo_dump(board)}",
                            notify=True,
                        )
                        self._kibo_stop()
                        break
                    self.info_set("current task", self.tr("无解，新开一局"))
                    _fresh, reason = self._kibo_reset(hwnd, board)
                    if reason != "ok":
                        self.log_info(self._kibo_note_reset_failure(reason), notify=True)
                        self._kibo_stop()
                        break
                    resets += 1
                    blocked.clear()
                    failed.clear()
                    stall = 0
                    self._kibo_timeout = None
                    continue

                self.info_set(
                    "current task",
                    self.tr("消奇波 剩 {cards} 张（计划 {pairs} 对）").format(cards=board.count, pairs=len(plan)),
                )
                self.log_info(f"奇波好伙伴：一次排出 {len(plan)} 对（剩 {board.count} 张，排不完 {len(left)} 张）")

                after = self._kibo_run_plan(hwnd, board, plan, blocked, failed, deadline)
                if after is None:
                    break
                if after.count == 0:
                    self.log_info("奇波好伙伴：盘面已清空", notify=True)
                    break

                if after.count >= board.count:
                    stall += 1
                    self.log_info(f"奇波好伙伴：这一轮没消掉牌（{board.count}→{after.count}），连续 {stall} 次")
                    if stall >= 2:
                        # 复核读数先过质量门：可解的四张牌若被读成「两张未知 +
                        # 两张不同图案」，不带黑名单也排不出对 —— 但那只能证明
                        # 「这份读数排不出来」，不能证明盘上无解。同一读数从主循环
                        # 进来会被未知比例拦下去重读，这里必须用同一套标准，
                        # 空计划不授权重置。
                        usable, unknown = self._kibo_board_usable(after)
                        if not usable:
                            shot = self._kibo_shot("stall_unknown", after, hwnd)
                            self.log_info(
                                f"奇波好伙伴：连续 {stall} 轮没消，但复核读数认不全"
                                f"（未知 {unknown}/{after.count}），先不判死局"
                                f"｜截图 {shot}",
                            )
                            self.sleep(0.3)
                            continue
                        # 「点不动」和「无解」是两件事：拿最新盘面、不带 blocked 重排一次，
                        # 还能排出对就说明牌本来消得掉、是我们的点击没生效 —— 这时候
                        # 重置等于把用户已经打了一半的一局白扔。
                        recheck, _ = plan_all(after.cells, after.bounds(padding), set(), limit=planning)
                        if recheck:
                            shot = self._kibo_shot("click_stuck", after, hwnd)
                            if self._kibo_switch_backend():
                                # 确实换了一条通道（后台投消息 → 真实鼠标）再试一轮
                                stall = 0
                                self.log_info(
                                    f"奇波好伙伴：盘面还能排出 {len(recheck)} 对，是点击没生效，"
                                    "本局改用真实鼠标重试（不重置）"
                                )
                                continue
                            self.log_info(
                                f"奇波好伙伴：盘面还能排出 {len(recheck)} 对，但连点 {stall} 轮都没反应，"
                                f"停下等人工确认｜截图 {shot}｜残留 {self._kibo_dump(after)}",
                                notify=True,
                            )
                            self._kibo_stop()
                            break
                        if resets >= max_resets:
                            shot = self._kibo_shot("stalled", after, hwnd)
                            self.log_info(
                                f"奇波好伙伴：重开 {resets} 次仍无进展，停下等人工确认"
                                f"｜截图 {shot}｜残留 {self._kibo_dump(after)}",
                                notify=True,
                            )
                            self._kibo_stop()
                            break
                        _fresh, reason = self._kibo_reset(hwnd, after)
                        if reason != "ok":
                            self.log_info(self._kibo_note_reset_failure(reason), notify=True)
                            self._kibo_stop()
                            break
                        resets += 1
                        blocked.clear()
                        failed.clear()
                        stall = 0
                        self._kibo_timeout = None
                else:
                    stall = 0
            else:
                # 循环自然跑完 = 到时长上限（所有 break 的路径都不会走到这里）。
                # 盘上还有牌就把「本局超时」记下来：不记的话，AutoMinigameTask
                # 下一轮又会进来，这里重建一份新的 300 秒、重置次数清零，
                # 时长上限就只限制了一次函数调用。
                if last_board is not None and last_board.count > 0:
                    self._kibo_timeout = {
                        "gen": int(getattr(self, "_session_generation", 0)),
                        "count": last_board.count,
                    }
                    self.log_info(
                        f"奇波好伙伴：到时长上限（{budget:.0f}s），本局先停，剩 {last_board.count} 张；"
                        "重新启用任务或开新一局后再继续",
                        notify=True,
                    )
        finally:
            self._kibo_restore_cursor(hwnd)
            frame = self.executor.nullable_frame()
            if frame is not None and self._can_input(hwnd):
                self._stalled_frame = (hwnd, self._kibo_pair_sample(frame).copy())
            self._kibo_board = None
            self.info_set("current task", self.tr("奇波好伙伴已停止"))

    def _kibo_read(self, hwnd=None):
        """截一帧并识别，读到更全的就换掉；读不到返回 None。

        截图前一定先把光标挪出棋盘（见 `_kibo_park_cursor`）：
        鼠标压在哪张牌上，游戏就把那张牌换成淡青高亮、图案一起偏色，
        模板分数掉到认不出的地步，那张牌就永远进不了配对计划。

        一帧里还有认不出的格子就再截一帧、比一比，留认得最全的：
        消除动画期间整盘会被冲淡，实测能一帧 49 张全判成 `?`，
        只截一帧就会把「动画中」误当成「识别失效」然后停手。
        """
        attempts = 1 + max(0, int(self.config.get("_未知重读次数", 3)))
        gap = max(0.0, float(self.config.get("_未知重读间隔(秒)", 0.15)))
        detector = None
        best = None
        best_unknown = None
        empty = None
        # 多留一轮：盘上只剩一两张时要再确认一次（理由见下面 count > 2 的分支）
        for attempt in range(attempts + 1):
            if attempt:
                self.sleep(gap)
            layout = best if best is not None else self._kibo_board
            self._kibo_park_cursor(hwnd, layout)
            frame = self.next_frame()
            if frame is None:
                break
            if detector is None:
                detector = self._kibo()
            board = detector.read(frame)
            if board is None:
                continue  # 这帧连底板都没找到，可能真是动画/退出了
            if board.count <= 0:
                # 单帧读到 0 张**不等于**盘面已清空：遮挡、消除动画或整盘闪光
                # 会让所有格子都掉到占用阈值以下，而底板还在。直接返回 0 张
                # 会被上层当成「打完了」收工，其实牌还在。再读一帧确认，
                # 后续读到牌就按那一帧继续。
                empty = board
                continue
            unknown = self._kibo_unknowns(board)
            if unknown == 0 and board.count > 2:
                self._kibo_last_frame = frame
                return board
            # 只剩一两张时**不能**就这么信：占用率不够的格子根本不会出现在读数里，
            # 也不算「未知」，于是过渡帧可能只留下 2 张已识别的牌、盘上其实还有 4 张。
            # 多读一帧，按「未知更少、其次张数更多」择优。
            if best is None or (unknown, -board.count) < (best_unknown, -best.count):
                best, best_unknown = board, unknown
                self._kibo_last_frame = frame
        # 只有从头到尾每一帧都是 0 张，才把它当「盘面已清空」交出去
        return best if best is not None else empty

    @staticmethod
    def _kibo_unknowns(board):
        return sum(1 for label in board.cells.values() if label < 0)

    def _kibo_board_usable(self, board):
        """这一帧读数能不能拿去排计划、判死局：所有入口共用同一套质量门。

        未知格占比过高说明整盘还在消除动画/闪光里。这种读数排不出对，
        只能证明「这份读数排不出来」，不能证明盘上无解 —— 直接拿去重置
        会把一局好牌扔掉。只剩 2 张时不看比例：1/2 必然超线，而按规则
        这两张就是一对，交给「末段直连」。

        Returns:
            (usable, unknown)：usable 为 False 时必须重读，不许继续判定。
        """
        if board is None:
            return False, 0
        unknown = self._kibo_unknowns(board)
        if board.count <= 0:
            return False, unknown
        if board.count > 2:
            tolerance = float(self.config.get("_未知容忍比例", 0.35))
            if unknown / board.count > tolerance:
                return False, unknown
        return True, unknown

    def _kibo_switch_backend(self):
        """换一条**真正不同**的输入通道；没有可换的返回 False。

        默认配置走的就是真实鼠标，「再换一次」只是原地踏步：清掉黑名单
        重试等于把同一份失败记录作废，不是修复。只有当前确实在用后台
        投消息、且一次都没成功点动过，才算真的换了通道。
        """
        backend = self._kibo_bg_click
        if backend is None:
            backend = bool(self.config.get("_后台点击", False))
        if not backend or self._kibo_click_ok:
            return False
        self._kibo_bg_click = False
        return True

    def _kibo_wait_reshuffle(self, hwnd, board, blocked, limit, padding):
        """这一帧排不出对时，等游戏自己重排卡片，再重新截图算一次。

        游戏在「盘上已经没有能配对的图」时会自动打乱卡片位置，所以
        「一开始算不出计划」不等于识别失效 —— 直接按识别失效停手，
        正好把游戏已经重排好的新盘面晾在那儿。这里等它重排、重新读一帧。

        **必须连续两帧读到同一个新盘面才算数**：重排有动画，只截一帧很可能
        拍到卡片滑到一半的画面，拿它去排计划会点错格子；更糟的是拿这种帧
        去做「识别失效」判定，会把本来能打完的局直接停掉。

        排不排得出计划交回调用方算 —— 重排之后必须先把按格子记的
        「复核失败对」清掉，否则旧的 blocked 会挡住新位置上的好对。

        Returns:
            重排落定的新盘面；一直没重排、一帧都没读到、或者「看到在变但
            始终没读到稳定帧」都返回 None。后一种情况会把
            `_kibo_reshuffle_unstable` 置真：调用方不能再拿这种帧去判
            无解/重置，只能停手。
        """
        rounds = max(1, int(self.config.get("_无解重读次数", 6)))
        gap = max(0.0, float(self.config.get("_无解重读间隔(秒)", 0.4)))
        self._kibo_reshuffle_unstable = False
        changed = None
        for _ in range(rounds):
            self.sleep(gap)
            fresh = self._kibo_read(hwnd)
            if fresh is None or fresh.count <= 0:
                # 这帧一张牌都没读到（动画/闪光），不能当结果，接着等
                continue
            if fresh.cells == board.cells:
                changed = None  # 又回到原盘面：重排还没开始，或刚才只是抖动
                continue
            if changed is not None and fresh.cells == changed.cells:
                return fresh  # 连续两帧一致 = 重排落定
            changed = fresh
        # 等满轮数：看到过变化但始终没确认下来。卡片可能还在滑，
        # 拿这种中间帧去排计划会点错格子，拿去判「识别失效」会把能打的局停掉，
        # 拿去判 dead_end 更会直接重置一局好牌 —— 所以只报告「不稳定」，不返回帧。
        if changed is not None:
            self._kibo_reshuffle_unstable = True
        return None

    def _kibo_last_pair(self, hwnd, board):
        """只剩 2 张时直接连：牌是成对出现的，这两张必然同图案。

        实测线上最后一局就卡在这里：盘上剩两张一模一样的牌、左右相邻，
        但左边那张因为卡面图案偏右 1~2px 只拿到 0.50 分 → 判成 `?` →
        排不出对 → 等重排（游戏不会重排，因为盘上「明明还有对」）→
        连续 5 帧认不全停手，一局白打。既然规则上这两张必然同型，
        只要位置上能连通就直接点，不用等认出图案。

        Returns:
            真点了返回 True；不是 2 张、连通不了、或开关关掉返回 False。
        """
        if board.count != 2 or not self.config.get("_末段直连", True):
            return False
        # 连不上就别死磕：最多试 3 次，仍剩 2 张就交回正常判定（会存档停手）
        if self._kibo_last_tries >= 3:
            return False
        cells = dict.fromkeys(board.cells, 0)  # 两张强制同型再交给求解器
        padding = 1 if self.config.get("_允许绕外圈", True) else 0
        plan, _ = plan_all(cells, board.bounds(padding), limit=1)
        if not plan:
            return False  # 中间被挡死，交回原来的判定流程
        first, second, turns = plan[0]
        if not self._can_input(hwnd):
            return True
        self.info_set("current task", self.tr("消奇波 最后两张"))
        self.log_info(f"奇波好伙伴：只剩 2 张，直接连 {first}↔{second}·{turns}折")
        self._kibo_last_tries += 1
        self._kibo_click(hwnd, board, first)
        low = max(0.0, float(self.config.get("_两击间隔下限(毫秒)", 250)) / 1000)
        high = max(low, float(self.config.get("_两击间隔上限(毫秒)", 600)) / 1000)
        self.sleep(random.uniform(low, high))
        self._kibo_click(hwnd, board, second)
        return True

    def _kibo_run_plan(self, hwnd, board, plan, blocked, failed, deadline=None):
        """按计划连续点完一批。

        每 `_校验间隔(对)` 对复核一次：把这一批里点过的格子拿到新画面上对一遍，
        有一张还在就说明这对没消（认错图案 / 点了没生效），立刻停手并交给上层重排。
        全部跑完再复核最后一帧，返回最新盘面。

        `deadline` 是活跃时间截止点（`active_time()` 口径）：外层 `self.loop`
        只在重新迭代时查超时，一批二十六对点起来要几十秒，不在这里逐对查
        就会越过整局时长上限继续点。
        """
        low = max(0.0, float(self.config.get("_两击间隔下限(毫秒)", 250)) / 1000)
        high = max(low, float(self.config.get("_两击间隔上限(毫秒)", 600)) / 1000)
        gap_low = max(0.0, float(self.config.get("_对间停顿下限(毫秒)", 180)) / 1000)
        gap_high = max(gap_low, float(self.config.get("_对间停顿上限(毫秒)", 450)) / 1000)
        if self._kibo_settle is None:
            self._kibo_settle = max(0.02, float(self.config.get("_消除确认时长(秒)", 0.12)))
        settle = self._kibo_settle
        every = int(self.config.get("_校验间隔(对)", 5))
        if every <= 0:
            # 0 = 只在计划跑完时复核一次，真正的一口气点完
            every = max(1, len(plan))
        endgame = int(self.config.get("_末段重读张数", 8))

        self._kibo_draw(board, full=True)
        batch = []
        for index, (first, second, turns) in enumerate(plan, 1):
            if deadline is not None and self.active_time() >= deadline:
                self.log_info("奇波好伙伴：到时长上限了，这一对不点了")
                return board
            if not self._can_input(hwnd):
                return None
            # board 在上一批复核时可能已经换成了新帧：这一对的两个坐标如果
            # 在新帧上认不出、或者已经换成别的图案，就不能再按旧计划点下去。
            label_a = board.cells.get(first)
            label_b = board.cells.get(second)
            if label_a is None or label_b is None or label_a < 0 or label_a != label_b:
                self.log_info("奇波好伙伴：新盘面上这一对已经不成立，停批回去重排")
                return board
            self._kibo_draw(board, (first, second, turns))
            self._kibo_click(hwnd, board, first)
            self.sleep(random.uniform(low, high))
            self._kibo_click(hwnd, board, second)
            self.sleep(settle)
            # 每对之间再随机歇一下：两段延时合起来约 0.6~1.1 秒一对，
            # 既留出消除动画的时间，也不会像机器一样匀速往下砸。
            if index < len(plan):
                self.sleep(random.uniform(gap_low, gap_high))
            batch.append((first, second, turns))

            # 残局边界：再点下去就进入「游戏会把剩下的牌挪到一起」的张数区间了。
            # 之后的坐标可能已经作废，先停批、读一帧交回上层重排，
            # 别把整批按旧计划点完。
            if endgame > 0 and index < len(plan) and board.count - 2 * index <= endgame:
                after = self._kibo_read(hwnd)
                if after is None:
                    return None
                # 残局时游戏会把剩下的牌挪到一起，格点坐标已经不可靠：
                # 拿旧坐标去比「还在不在」会得出「全消了」的错误结论
                # （第一对根本没点动也会这么写）。所以这里只报「重读了」，
                # 不报消除数量，判定交回上层的停滞检查。
                self.log_info(f"奇波好伙伴：点完这批 {len(batch)} 对进入残局区间，先重读（剩 {after.count} 张）")
                return after

            last = index == len(plan)
            if len(batch) < every and not last:
                continue
            after = self._kibo_read(hwnd)
            if after is None:
                return None
            stale = [pair for pair in batch if pair[0] in after.cells or pair[1] in after.cells]
            self._kibo_log_batch(batch, stale, after)
            if stale and len(stale) == len(batch) and not self._kibo_click_ok:
                # 连续几批全都没消、而且一次都没成功过：才认定后台点击真的不通。
                # 只失败一批不够——动画拖住、窗口刚失去焦点都会造成同样现象，
                # 而一旦误判就去点真实鼠标，之后每对要多花两秒。
                self._kibo_bg_miss += 1
                if self._kibo_bg_miss >= int(self.config.get("_降级确认批次", 2)) and self._kibo_switch_backend():
                    self.log_info("奇波好伙伴：后台点击连续没反应，本局改用真实鼠标")
            else:
                self._kibo_bg_miss = 0
            if stale:
                for first, second, _ in stale:
                    key = (first, second)
                    failed[key] = failed.get(key, 0) + 1
                    if failed[key] >= PAIR_RETRY_LIMIT:
                        blocked.add(key)
                # 只错了一部分多半是动画还没放完就点下一对：把间隔调大一点再试
                tighter = min(0.5, round(settle * 1.5, 3))
                if len(stale) < len(batch) and tighter > settle:
                    self._kibo_settle = tighter
                    self.log_info(f"奇波好伙伴：点太快了，消除确认时长调到 {tighter:.2f}s")
                return after
            self._kibo_click_ok = True
            batch.clear()
            board = after
            self._kibo_board = after
        return board

    # ── 动作 ────────────────────────────────────────────────

    def _kibo_click(self, hwnd, board, cell):
        """点牌中心附近（±10% 内随机），避免每次同一像素。"""
        box = board.boxes.get(cell)
        if box is None:
            return False
        width, height = board.size
        if width <= 0 or height <= 0:
            return False
        x, y, w, h = box
        center_x = x + w / 2 + random.uniform(-0.1, 0.1) * w
        center_y = y + h / 2 + random.uniform(-0.1, 0.1) * h
        if not self._can_input(hwnd):
            return False
        return self._kibo_click_xy(
            hwnd,
            round(self.width * center_x / width),
            round(self.height * center_y / height),
        )

    def _kibo_click_xy(self, hwnd, x, y):
        """点一下客户区坐标 (x, y)。

        两条通道：
        - 后台点击（`_后台点击=True`）：往窗口投 WM_LBUTTONDOWN/UP，不碰系统光标。
          实测这游戏不认，所以默认关着。
        - 原生鼠标（默认）：SetCursorPos + mouse_event，单次约 30ms。
          框架的 `click_at` 走 `run_at_window_pos`：移动 → 睡 0.5s → 点 →
          再睡 0.5s → 还原光标，单次 1.1s，26 对光这一项就要 60 秒。
        """
        backend = self._kibo_bg_click
        if backend is None:
            backend = bool(self.config.get("_后台点击", False))
        if backend:
            interaction = getattr(getattr(self, "executor", None), "interaction", None)
            post = getattr(interaction, "post", None)
            if post is not None:
                try:
                    import time as _time

                    import win32api
                    import win32con

                    with contextlib.suppress(Exception):
                        interaction.try_activate()
                    down_time = max(1, int(self.config.get("_点击按下时长(毫秒)", 8))) / 1000
                    pos = win32api.MAKELONG(int(x), int(y))
                    post(win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, pos)
                    _time.sleep(down_time)
                    post(win32con.WM_LBUTTONUP, 0, pos)
                    return True
                except Exception as exc:
                    self.log_info(f"奇波好伙伴：后台点击不可用（{exc}），改用真实鼠标")
        self._kibo_fast_click(hwnd, x, y)
        return True

    def _kibo_focus(self, hwnd):
        """确保游戏在前台。

        真实鼠标点击是系统级注入，点的是屏幕坐标——游戏在后台时这一下会
        落到别的窗口上，既点不动牌，还可能误操作别的程序。
        """
        handle = getattr(hwnd, "handle", hwnd)
        try:
            import win32gui

            if handle and win32gui.GetForegroundWindow() == int(handle):
                return True
        except Exception:
            pass
        window = getattr(
            getattr(getattr(self, "executor", None), "device_manager", None),
            "hwnd_window",
            None,
        )
        try:
            if window is None:
                return False
            window.bring_to_front()
            self.sleep(0.05)
            return bool(window.is_foreground())
        except Exception as exc:
            self.log_info(f"奇波好伙伴：切前台失败（{exc}），本轮改用框架点击")
            return False

    def _kibo_fast_click(self, hwnd, x, y):
        """原生鼠标点击：移过去 → 按下 → 抬起，约 30ms。

        比框架 click_at 省掉两次 0.5 秒的固定等待。把光标挪到目标上是有代价的
        （会触发那张牌的悬停高亮），但只在点击的瞬间，之后截图前会挪开。
        """
        handle = getattr(hwnd, "handle", hwnd) if hwnd is not None else None
        if not self.config.get("_原生点击", True) or not self._kibo_native_ok:
            # 子会话（云游戏等）的 hwnd 是远端编号，ClientToScreen / SetCursorPos /
            # mouse_event 全都作用在本机桌面上，点了也到不了游戏；
            # 官方 `child_session_window_id` 的注释明写「不能传给宿主 Win32 API」。
            self.click_at(x, y)
            return
        if not self._kibo_focus(hwnd):
            # 切不到前台就别盲点：退回框架路径，它自己会激活窗口
            self.click_at(x, y)
            return
        try:
            import time as _time

            import win32api
            import win32con
            import win32gui

            if handle is not None:
                screen_x, screen_y = win32gui.ClientToScreen(handle, (int(x), int(y)))
            else:
                screen_x, screen_y = int(x), int(y)
            win32api.SetCursorPos((int(screen_x), int(screen_y)))
            move_wait = max(0, int(self.config.get("_鼠标移动等待(毫秒)", 25))) / 1000
            if move_wait > 0:
                _time.sleep(move_wait)
            # 这几十毫秒里用户可能切了窗口、挪了光标，或者有置顶窗口盖到点上：
            # 不复查就按下，这一下就落到别的程序里去了。取消本次输入即可，
            # 不能退回 click_at —— 那条路会重新激活窗口，正是我们想避免的。
            if not self._can_input(hwnd):
                return
            actual = win32api.GetCursorPos()
            target = win32gui.WindowFromPoint(actual)
            near = abs(actual[0] - int(screen_x)) <= 1 and abs(actual[1] - int(screen_y)) <= 1
            on_game = target == handle or (handle is not None and win32gui.IsChild(handle, target))
            if not (near and on_game):
                self.log_debug("奇波好伙伴：按下前光标或窗口变了，取消这次点击")
                return
            down_time = max(1, int(self.config.get("_点击按下时长(毫秒)", 8))) / 1000
            win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
            _time.sleep(down_time)
            win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        except Exception as exc:
            # 原生注入失败（权限/桌面会话异常）就退回框架路径，慢但能点
            self.log_info(f"奇波好伙伴：原生鼠标点击不可用（{exc}），退回框架点击")
            self.click_at(x, y)

    @staticmethod
    def _kibo_board_rect(board, width, height):
        """棋盘在客户区里的范围 (left, top, right, bottom)，像素。

        有底板就用底板的真实外框（读数来自上一帧，比例稳定），
        没有就退回经验比例，宁可多框一点也别漏掉正在悬停的那张牌。
        """
        if board is not None and board.panel is not None and board.size[0] > 0:
            px, py, pw, ph = board.panel
            fw, fh = board.size
            # 卡牌有投影，牌面比底板略大，四周再各放宽 1.5%
            pad_x = 0.015 * width
            pad_y = 0.015 * height
            return (
                px / fw * width - pad_x,
                py / fh * height - pad_y,
                (px + pw) / fw * width + pad_x,
                (py + ph) / fh * height + pad_y,
            )
        return (0.24 * width, 0.10 * height, 0.76 * width, 0.90 * height)

    @staticmethod
    def _kibo_offboard_xy(rect, width, height):
        """挑一个棋盘外的落点：优先左右空白带，两边都挤就退回左上角。

        走侧边而不是四个角，是因为棋盘左右基本都是空背景，
        不容易误踩到别的按钮上；取竖直中线是为了离最上/最下的牌都远。
        """
        left, top, right, bottom = rect
        mid_y = (top + bottom) / 2
        margin = max(10.0, 0.02 * width)
        if left - margin >= 8:
            return left - margin, mid_y
        if right + margin <= width - 8:
            return right + margin, mid_y
        return max(4.0, 0.02 * width), max(4.0, 0.03 * height)

    def _kibo_park_cursor(self, hwnd, board=None):
        """把真实光标挪到棋盘外，再截图。

        这不是为了「点得准」，而是为了「看得准」：鼠标停在哪张牌上，
        游戏就把那张牌的底色换成淡青高亮、图案一起偏色，识别最容易在
        这张牌上失手——看起来就像「中间那张永远不点」。
        只在光标确实压在棋盘内时才动它，已经在外面就一分钱不花；
        挪完要等高亮淡出，立刻截会拍到残影。
        """
        if not self.config.get("_移开鼠标", True) or hwnd is None:
            return
        width, height = self.width, self.height
        if width <= 0 or height <= 0:
            return
        try:
            import ctypes
            from ctypes import wintypes

            import win32gui

            handle = getattr(hwnd, "handle", hwnd)
            point = wintypes.POINT()
            ctypes.windll.user32.GetCursorPos(ctypes.byref(point))
            client_x, client_y = win32gui.ScreenToClient(handle, (point.x, point.y))

            rect = self._kibo_board_rect(board, width, height)
            left, top, right, bottom = rect
            if not (left <= client_x <= right and top <= client_y <= bottom):
                return  # 光标不在棋盘上，不用打扰
            if self._kibo_parked is None:
                self._kibo_parked = ((point.x, point.y), None)

            target_x, target_y = self._kibo_offboard_xy(rect, width, height)
            screen_x, screen_y = win32gui.ClientToScreen(handle, (int(target_x), int(target_y)))
            ctypes.windll.user32.SetCursorPos(int(screen_x), int(screen_y))
            self._kibo_parked = (self._kibo_parked[0], (int(target_x), int(target_y)))

            wait = max(0, int(self.config.get("_移开鼠标等待(毫秒)", 150))) / 1000
            if wait > 0:
                self.sleep(wait)
        except Exception as exc:
            self.log_info(f"奇波好伙伴：光标没能移开（{exc}），继续跑")

    def _kibo_restore_cursor(self, hwnd):
        """收尾把开跑前挪走的光标还回去；用户中途自己动过就不打扰。"""
        spot, parked_at = self._kibo_parked or (None, None)
        self._kibo_parked = None
        if spot is None or parked_at is None or hwnd is None:
            return
        try:
            import ctypes
            from ctypes import wintypes

            import win32gui

            handle = getattr(hwnd, "handle", hwnd)
            point = wintypes.POINT()
            ctypes.windll.user32.GetCursorPos(ctypes.byref(point))
            now_x, now_y = win32gui.ScreenToClient(handle, (point.x, point.y))
            if abs(now_x - parked_at[0]) > 8 or abs(now_y - parked_at[1]) > 8:
                return  # 光标已经不在我们放的位置，说明用户自己挪过
            ctypes.windll.user32.SetCursorPos(int(spot[0]), int(spot[1]))
        except Exception:
            pass

    def _kibo_reset(self, hwnd, board=None):
        """点右侧「重置」新开一局，并把前后画面存下来。

        「重置」不是刷新当前盘，而是**整张牌面换新的**：已经消掉的进度、已经
        排好的计划全部作废。所以只当真正的死局才用，用完必须重新读盘重新排；
        读不到新盘面就返回 None，由上层停手——绝不拿旧盘面接着点。

        点之前先存一张截图（默认存 logs/kibo_shots）：万一这次重置是误判，
        事后还能看出当时盘面长什么样。

        Returns:
            (fresh, reason)：fresh 是新盘面（拿不到为 None），reason 说明原因：
            - "ok"：点了重置并读到新盘面；
            - "shot_failed"：截图没存下来，**根本没有点**重置；
            - "no_input"：窗口当前不可输入，**没有点**重置；
            - "timeout"：点了重置，但没等到新盘面。
            后三种必须分开报，否则用户会照着「已点重置」的提示去查一个
            根本没发生的问题。
        """
        wants_shot = bool(self.config.get("_重置截图", True)) and bool(self.config.get("_诊断截图", True))
        if wants_shot and self._kibo_shot("reset_before", board, hwnd) is None:
            # 存档失败还照点，原盘面就再也补不回来了 —— 这种时候宁可不重置。
            self.log_info("奇波好伙伴：重置前截图没存下来，这次不重置（请检查截图目录是否可写）")
            return None, "shot_failed"
        if not self._can_input(hwnd):
            return None, "no_input"
        center_x = float(self.config.get("_重置按钮X", 0.821))
        center_y = float(self.config.get("_重置按钮Y", 0.491))
        self.log_info("奇波好伙伴：无解，点「重置」新开一局（不是刷新，牌面会整张换掉）")
        self._kibo_click_xy(hwnd, round(self.width * center_x), round(self.height * center_y))
        self.sleep(0.8)
        if self.config.get("_重置截图", True):
            # 点完立刻留一张：能看出「重置」按钮到底打开了什么界面
            self._kibo_shot("reset_after", None, hwnd)

        # 新开一局有开局动画，盘面要过几秒才出来，所以轮询到认得全的盘为止
        timeout = max(1.0, float(self.config.get("_重开等待(秒)", 10.0)))
        tolerance = float(self.config.get("_未知容忍比例", 0.35))
        for _ in self.loop(time_out=timeout, yield_frame=False, raise_if_time_out=False):
            if not self._can_input(hwnd):
                return None, "no_input"
            fresh = self._kibo_read(hwnd)
            if fresh is not None and fresh.count > 0:
                # 和点重置之前那副一模一样 = 重置压根没生效（按钮没点到，
                # 或者还在旧局里）。这种时候报「新局已开」会清掉失败记录、
                # 再拿旧盘面重新排一遍，等于原地打转。
                if board is not None and fresh.cells == board.cells:
                    self.log_debug("奇波好伙伴：盘面还是旧的那副，重置没生效，接着等")
                    self.sleep(0.3)
                    continue
                unknown = self._kibo_unknowns(fresh)
                if unknown == 0 or unknown / fresh.count <= tolerance:
                    self.log_info(f"奇波好伙伴：新局已开，{fresh.count} 张，重新排")
                    return fresh, "ok"
            self.sleep(0.3)
        self._kibo_shot("reset_timeout", None, hwnd)
        return None, "timeout"

    @staticmethod
    def _kibo_note_reset_failure(reason):
        """重置失败时该说什么：先分清「没点」和「点了没等到」。

        两种情形对用户的要求完全不同——截图目录不可写要去改设置，
        没等到新盘面要看画面。混成一句话会让人朝错的方向查。
        """
        if reason == "shot_failed":
            return "奇波好伙伴：重置前截图没存下来，这次没有点重置，停下等人工确认（请检查「调试截图目录」是否可写）"
        if reason == "no_input":
            return "奇波好伙伴：窗口当前不可输入，这次没有点重置，停下等人工确认"
        return "奇波好伙伴：点了重置但没等到新盘面，停下等人工确认（截图存在 logs/kibo_shots）"

    # ── 日志与调试 ──────────────────────────────────────────

    def _kibo_shot_dir(self):
        """截图存档目录，默认 <项目根>/logs/kibo_shots；建不出来返回 None。

        不用框架的 screenshots/：那边超过 300MB 或超过 7 天会被自动清掉，
        而这些图是留着给人排查的，清掉就白拍了。
        """
        folder = str(self.config.get("_调试截图目录", "") or "").strip()
        if not folder:
            # src/tasks/trigger/auto_kibo_pair_task.py → 上三级就是项目根
            folder = str(Path(__file__).resolve().parents[3] / "logs" / "kibo_shots")
        try:
            path = Path(folder)
            path.mkdir(parents=True, exist_ok=True)
            return path
        except OSError as exc:
            # 目录名指到一个普通文件、没有写权限等等：调用方按「没存下来」处理
            self.log_info(f"奇波好伙伴：截图目录不可用（{exc}）")
            return None

    def _kibo_shot(self, tag, board=None, hwnd=None, frame=None):
        """存一张 png 到存档目录，返回路径（存不下来返回 None）。

        有盘面时同时存一张标注件：每格画框，认出来的写类别号，认不出的标红
        写 `?`——事后只看原图分不清是「认错了」还是「漏认了」，标注件能。
        """
        if not self.config.get("_诊断截图", True):
            return None
        try:
            import cv2
            import numpy as np
        except Exception as exc:
            self.log_info(f"奇波好伙伴：截图存档不可用（{exc}）")
            return None
        try:
            if frame is None:
                self._kibo_park_cursor(hwnd, board)
                frame = self.next_frame()
            if frame is None:
                return None
            image = np.asarray(frame)[:, :, :3].copy()
            folder = self._kibo_shot_dir()
            if folder is None:
                return None
            name = f"{time.strftime('%Y%m%d-%H%M%S')}_{tag}"
            raw_path = folder / f"{name}.png"
            self._kibo_write_png(cv2, raw_path, image)
            if board is None or board.size[0] <= 0:
                return str(raw_path)
            marked = image.copy()
            # 盘面坐标在识别器的参考帧里（见 kibo_pair_detector.REFERENCE_WIDTH），
            # 存档的却是采集原分辨率的原图，画框前得按比例缩回去 ——
            # 否则 4K 截图上整框会缩在左上角一小块，标注件直接作废。
            fw, fh = board.size
            if fw <= 0 or fh <= 0:
                return str(raw_path)
            scale_x = image.shape[1] / fw
            scale_y = image.shape[0] / fh
            for cell, box in board.boxes.items():
                x, y, w, h = box
                x, y, w, h = x * scale_x, y * scale_y, w * scale_x, h * scale_y
                label = board.cells.get(cell, -1)
                # 认不出的格标红写 ?、认出来的标绿写类别号
                color = (0, 0, 255) if label < 0 else (0, 150, 0)
                text = f"{cell[0]},{cell[1]}:{'?' if label < 0 else label}"
                cv2.rectangle(marked, (int(x), int(y)), (int(x + w), int(y + h)), color, 2)
                # 文字压在牌的左上角内侧、垫一块实心底色：牌面是浅木色，
                # 直接画细字在上面根本看不清（截图缩小后更糊）。
                scale, thick = 0.55, 1
                (tw, th), base = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, thick)
                x1, y1 = int(x), int(y)
                cv2.rectangle(marked, (x1, y1), (x1 + tw + 5, y1 + th + base + 3), color, -1)
                cv2.putText(
                    marked,
                    text,
                    (x1 + 2, y1 + th + 2),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    scale,
                    (255, 255, 255),
                    thick,
                    cv2.LINE_AA,
                )
            marked_path = folder / f"{name}_marked.png"
            self._kibo_write_png(cv2, marked_path, marked)
            return str(marked_path)
        except Exception as exc:
            self.log_info(f"奇波好伙伴：截图没存下来（{exc}）")
            return None

    @staticmethod
    def _kibo_write_png(cv2, path, image):
        """用 imencode + 显式文件写入：cv2.imwrite 遇到中文路径会直接失败。

        不用 `ndarray.tofile()`：它把关闭交给底层，写满、关闭失败都拿不到
        返回值（NumPy 的关闭路径会忽略 fclose 的结果），于是可能返回一个
        被截断的 png 路径，调用方据此允许重置，原盘面就再也补不回来了。
        这里自己写、自己核字节数、自己借 with 传播关闭错误。
        """
        ok, buffer = cv2.imencode(".png", image)
        if not ok:
            raise OSError(f"编码失败：{path}")
        data = buffer.tobytes()
        with path.open("wb") as handle:
            written = handle.write(data)
            handle.flush()
        if written != len(data):
            raise OSError(f"写入不完整：{path}（{written}/{len(data)} 字节）")

    @staticmethod
    def _kibo_dead_verdict(board):
        """排不出对时判断该不该点「重置」。

        - "no_pair"：连两张同图案的都没有 → 识别已经失效，停手。
        - "suspect"：还有认不出的牌，或某类图案剩奇数张 → 牌是成对的，数目对不上
          只可能是认错了/漏认了一张，此时「无解」是假的，重置会把能解的盘面扔掉。
        - "dead_end"：数目都对得上，就是真的走不通 → 才值得新开一局。
        """
        if pairable_types(board.cells) == 0:
            return "no_pair"
        if KiboPairGameplayMixin._kibo_unknowns(board) or KiboPairGameplayMixin._kibo_odd_types(board):
            return "suspect"
        return "dead_end"

    @staticmethod
    def _kibo_suspect_hint(board):
        """写清「为什么说这帧认错了」：漏认几张、哪类剩奇数张。"""
        parts = []
        unknown = KiboPairGameplayMixin._kibo_unknowns(board)
        if unknown:
            parts.append(f"有 {unknown} 张没认出来")
        odd = KiboPairGameplayMixin._kibo_odd_types(board)
        if odd:
            parts.append(odd)
        return "、".join(parts) or "数目对不上"

    @staticmethod
    def _kibo_odd_types(board):
        """某几种图案剩奇数张就写出来，否则返回空串。

        牌一定是成对出现的，剩奇数张只可能是「有张牌认错了、或没认出来」。
        这时候的「无解」是假的，点重置等于把一张能解的盘面直接扔掉。
        """
        odd = [f"图案{label}剩{count}张" for label, count in sorted(type_counts(board.cells).items()) if count % 2]
        return "、".join(odd)

    def _kibo_log_batch(self, batch, stale, after):
        """一批点完写一行，日志量从「每对一行」降到「每 5 对一行」。"""
        detail = " ".join(f"({a[0]},{a[1]})↔({b[0]},{b[1]})·{t}折" for a, b, t in batch)
        if stale:
            miss = " ".join(f"({a[0]},{a[1]})↔({b[0]},{b[1]})" for a, b, _ in stale)
            self.log_info(f"奇波好伙伴：复核发现 {len(stale)} 对没消（{miss}）｜这批 {detail}｜剩 {after.count} 张")
            return
        self.log_info(f"奇波好伙伴：消掉 {len(batch)} 对，剩 {after.count} 张｜{detail}")

    @staticmethod
    def _kibo_dump(board):
        """把残留盘面写进日志，方便事后判断是「真无解」还是「识别错了」。

        未知格单独计数，不再逐个印 `?`：一帧 49 张全认不出时，原来会打一整行
        没人看得懂的坐标，看不出「这帧根本不能用」。
        但只剩个位数时必须把坐标和分数写出来 —— 有了坐标才能跟原图对位，
        有了分数才能分辨「差一点过阈值（0.5x）」还是「完全不是一回事（0.1x）」。
        """
        items = sorted(board.cells.items(), key=lambda kv: (kv[0][1], kv[0][0]))
        known = [f"{cell}{label}" for cell, label in items if label >= 0]
        unknown = [f"{cell}?{board.scores.get(cell, 0.0):.2f}" for cell, label in items if label < 0]
        head = f"{board.count} 张"
        if unknown:
            head += f"（其中 {len(unknown)} 张不认识 {' '.join(unknown)}）"
        return f"{head}：{' '.join(known)}" if known else f"{head}：一张都没认出来"

    def _kibo_draw(self, board, move=None, full=False):
        if not self.config.get("画调试框", True):
            return
        width, height = board.size
        if width <= 0 or height <= 0:
            return

        def to_box(cell):
            x, y, w, h = board.boxes[cell]
            return self.box_of_screen(x / width, y / height, (x + w) / width, (y + h) / height)

        if full:
            cells = [cell for cell in board.cells if cell in board.boxes]
            self.draw_boxes("kibo_cells", [to_box(cell) for cell in cells])
        if move:
            self.draw_boxes(
                "kibo_pair",
                [to_box(move[0]), to_box(move[1])],
                color="green",
            )
