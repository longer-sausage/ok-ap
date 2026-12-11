"""检测器回归测试：用两张真实截图锁住「网格钉在底板上」这套逻辑。

背景（都被这两张图卡住过）：
* 盘面满时 52 张要全认出来；
* 残局只剩 8 张时，格点不能靠牌去反推，否则步距被算成 2 倍、原点偏半格，
  中间那张牌永远进不了 cells，就永远点不到它；
* 盘外的白色计时条不能当成牌（会让计数 +1，并把纵向原点顶到半格上）。
"""

import unittest
from pathlib import Path

import cv2
from src.image.kibo_pair_detector import KiboPairDetector
from src.image.kibo_pair_solver import best_move

SAMPLES = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "kibo"


def load(name):
    frame = cv2.imread(str(SAMPLES / name))
    if frame is None:
        raise unittest.SkipTest(f"缺少样本 {name}")
    return frame


class KiboDetectorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.detector = KiboPairDetector()

    def test_full_board(self):
        board = self.detector.read(load("kibo_full.jpg"))
        self.assertIsNotNone(board)
        self.assertEqual(board.count, 52)
        self.assertEqual((board.cols, board.rows), (10, 8))
        # 满盘时图案必须全部认得，出现 ? 就说明裁剪中心又偏了
        self.assertEqual([cell for cell, label in board.cells.items() if label < 0], [])

    def test_tail_board_keeps_grid(self):
        board = self.detector.read(load("kibo_tail.jpg"))
        self.assertIsNotNone(board)
        self.assertEqual(board.count, 8)
        self.assertEqual((board.cols, board.rows), (10, 8))
        self.assertIsNotNone(board.panel, "残局也必须靠底板拿格点")
        self.assertEqual([cell for cell, label in board.cells.items() if label < 0], [])
        # 8 张牌两两成对，4 对都得能被求解器连上
        move = best_move(board.cells, set(), board.bounds(1))
        self.assertIsNotNone(move)
        self.assertEqual(len(board.cells), 8)

    def test_tail_board_still_active(self):
        # 以前 is_active 要求 ≥10 张，残局会被当成「小游戏已结束」直接退出
        self.assertTrue(self.detector.is_active(load("kibo_tail.jpg")))

    def test_hovered_card_is_detected(self):
        """只剩 2 张、其中一张被鼠标悬停高亮（底色淡青）。

        旧判据是「三通道都高 + 通道差 < 32」，悬停那张通道差 48 → 被当成空格，
        于是盘上只读到 1 张、求解器给不出对子、直接停手收工。
        这就是「最后中间那张一直没点」。
        """
        frame = load("kibo_last2.jpg")
        board = self.detector.read(frame)
        self.assertIsNotNone(board)
        self.assertEqual(board.count, 2, "悬停那张牌必须算进来")
        self.assertEqual([cell for cell, label in board.cells.items() if label < 0], [])
        self.assertEqual(len(set(board.cells.values())), 1, "两张必须是同一图案")
        move = best_move(board.cells, set(), board.bounds(1))
        self.assertIsNotNone(move, "这两张牌必须能被连起来")

    def test_panel_top_may_be_covered(self):
        """底板顶边被计时条吃掉时（三张样本的顶边 129/150/152 各不同），格点不能跟着下移。"""
        origins = {}
        for name in ("kibo_full.jpg", "kibo_tail.jpg", "kibo_last2.jpg"):
            board = self.detector.read(load(name))
            origins[name] = board.origin
        ys = [origin[1] for origin in origins.values()]
        self.assertLess(max(ys) - min(ys), 3.0, f"纵向首格漂了：{origins}")

    def test_no_board(self):
        frame = load("kibo_full.jpg").copy()
        frame[:] = (200, 200, 215)
        self.assertIsNone(self.detector.read(frame))
        self.assertFalse(self.detector.is_active(frame))

    def test_last_two_same_type_both_recognized(self):
        """4K 帧缩到 1920 后图标偏右 1~2px，旧裁剪会把左边那张判成 ?。

        线上原样（2026-12-11 00:18）：盘上只剩两张一模一样的牌、左右相邻，
        左边那张只拿到 0.50 分 → `?` → 排不出对 → 停手，一局白打。
        卡面图案并不居中，而 _detail 是高通滤波，偏 1px 分数就从 0.78 掉到 0.50；
        扫描（SWEEP_RADIUS）本来就该把这种「差一点点」的救回来。
        """
        frame = load("kibo_last2_4k.jpg")
        strict = KiboPairDetector(sweep=0).read(frame)
        self.assertEqual(strict.count, 2)
        # 关掉扫描时能复现那个 ?（分数贴着阈值）
        self.assertEqual([lab for lab in strict.cells.values() if lab < 0], [-1])

        board = KiboPairDetector(sweep=2).read(frame)
        self.assertEqual(board.count, 2)
        self.assertEqual([lab for lab in board.cells.values() if lab < 0], [])
        # 两张是同一个图案 —— 这正是「能连成一对」的前提
        self.assertEqual(len(set(board.cells.values())), 1)

    def test_grid_is_stable_after_erase(self):
        """擦掉一对牌后，(列,行) 编号必须保持不变 —— 复核和拉黑都依赖它。"""
        frame = load("kibo_tail.jpg")
        board = self.detector.read(frame)
        cell = sorted(board.cells)[0]
        x, y, w, h = board.boxes[cell]
        frame[y : y + h, x : x + w] = (120, 172, 202)  # 涂成底板色
        again = self.detector.read(frame)
        self.assertIsNotNone(again)
        self.assertNotIn(cell, again.cells)
        self.assertEqual(again.count, board.count - 1)
        # 其余牌的编号一个都不能变
        for other in board.cells:
            if other != cell:
                self.assertIn(other, again.cells)
                self.assertEqual(again.cells[other], board.cells[other])


if __name__ == "__main__":
    unittest.main()
