"""Shared production settings for manual and queued home visits."""

from ok import ConfigOption, og

REUSE_LAYOUT = "复用生产建筑位置"
HOME_SETTINGS_OPTION = ConfigOption(
    "家园设置",
    default={REUSE_LAYOUT: True},
    config_description={REUSE_LAYOUT: "按账号保存建筑布局，回访时核对当前页面。关闭后每次重新扫描。"},
)


def reuse_building_layout() -> bool:
    config = getattr(og, "global_config", None)
    return config is None or config.get_config(HOME_SETTINGS_OPTION).get(REUSE_LAYOUT, True) is True
