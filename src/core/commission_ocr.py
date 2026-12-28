"""国服委托背包与日活的界面词，不参与从客户端同步的关卡名匹配。"""

import json
import re
from collections.abc import Mapping
from pathlib import Path

_TEXT = {
    "daily_spend",
    "daily_activity",
    "daily_claim",
    "daily_cost",
    "expiry_note",
    "bag",
    "bag_items",
    "timed_droplet",
    "droplet",
    "power",
    "total_stock",
    "owned",
    "use_item",
    "obtained",
    "close_gain",
}
_PATTERNS = {"payment", "expires", "effect", "ordinary_effect"}


def inventory_ocr(lang_root: Path, stages: Mapping[str, object]) -> dict[str, dict[str, object]]:
    source = lang_root / "manual" / "commission.json"
    data = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.keys() & stages.keys():
        raise ValueError("委托库存识别词与客户端关卡表冲突")
    # 使用前必须具备核销所需的获得标题、关闭提示和库存文本。
    if (_TEXT | _PATTERNS) - data.keys():
        raise ValueError("委托库存识别词缺项")
    for key, entry in data.items():
        node = entry.get("zh_CN") if isinstance(entry, dict) else None
        kind = "pattern" if key in _PATTERNS else "string"
        if not isinstance(node, dict) or node.keys() != {kind}:
            raise ValueError(f"委托库存识别词类型错误 {key}")
        value = node[kind]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"委托库存识别词为空 {key}")
        if kind == "pattern":
            try:
                re.compile(value)
            except (re.error, OverflowError) as exc:
                raise ValueError(f"委托库存识别表达式无效 {key}") from exc
    return data
