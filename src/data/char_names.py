"""角色绑定名的稳定标识与归一化。

放在 data 层：绑定名是跨语言、跨存档的纯数据约定，不依赖任何角色实现。
"""

BASE_CHAR_NAME = "BaseChar"


def normalize_binding_name(name: str | None) -> str:
    """兼容旧绑定的空值、未知标识和旧基类名。"""
    if name is None or name in ("unknown", "BaseChara"):
        return BASE_CHAR_NAME
    return name
