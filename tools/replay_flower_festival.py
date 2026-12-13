"""对保存的完整花会截图逐张预测下一步，不连接游戏或发送输入。

uv run python -m tools.replay_flower_festival --last claim_mission screenshots/reward.png
"""

import argparse
import logging
from functools import cache
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
from ok.feature.FeatureSet import FeatureSet
from onnxocr.onnx_paddleocr import ONNXPaddleOcr

from src.config import config
from src.tasks.onetime.flower_festival_task import DIRECTIONS, FlowerFestivalTask


@cache
def _ocr_lib(lib):
    return ONNXPaddleOcr(logger=logging.getLogger(__name__), use_angle_cls=False, use_npu=False, use_openvino=True)


def replay(frame: np.ndarray, *, last: str = "", direction: str = "结缘", high_score: bool = False):
    """每张图使用独立的决策状态，返回 1920×1080 逻辑坐标。"""
    height, width = frame.shape[:2]
    matching = config["template_matching"].copy()
    # ok-script 默认从入口脚本所在目录找模板，模块入口位于 tools/。
    matching["template_folder"] = str(Path(__file__).resolve().parents[1] / matching["template_folder"])
    executor = SimpleNamespace(
        config=config,
        debug=False,
        locale="zh_CN",
        scene=None,
        method=SimpleNamespace(width=width, height=height),
        device_manager=SimpleNamespace(supported_ratio=16 / 9),
        blocked_by_pause=lambda: False,
        text_fix={},
        ocr_po_translation=None,
        ocr_lib=_ocr_lib,
        feature_set=FeatureSet(debug=False, coco_json="", **matching),
    )
    task = FlowerFestivalTask(executor, SimpleNamespace(tr=str))
    task.config = dict(task.default_config)
    task.config["修行方向"] = direction
    task.config["高分修行"] = high_score
    return task.planner.decide(frame, DIRECTIONS.index(direction), last)


def main(argv=None):
    parser = argparse.ArgumentParser(description="逐张回放花会截图，输出下一步和逻辑坐标。未识别时输出 None。")
    parser.add_argument("images", type=Path, nargs="+", help="完整游戏截图，支持中文路径")
    parser.add_argument("--last", default="", help="各截图的上一步动作名，如 claim_mission")
    parser.add_argument("--direction", choices=DIRECTIONS, default="结缘", help="修行方向")
    parser.add_argument("--high-score", action="store_true", help="启用高分修行策略")
    args = parser.parse_args(argv)
    for path in args.images:
        try:
            data = np.frombuffer(path.read_bytes(), dtype=np.uint8)
            frame = cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None
        except (OSError, cv2.error) as error:
            parser.error(f"无法读取截图 {path}，{error}")
        if frame is None:
            parser.error(f"无法解码截图 {path}")
        step = replay(frame, last=args.last, direction=args.direction, high_score=args.high_score)
        print(path, step, sep="\t")


if __name__ == "__main__":
    main()
