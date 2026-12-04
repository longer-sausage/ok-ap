"""Game actions and the physical PC bindings shared by all tasks."""

from string import ascii_lowercase, digits

from ok import ConfigOption, og

# Keys on the left are the defaults used in the task logic and HUD slot detection.
# Linked game actions share a setting. Menu clicks and minigame input are independent.
ACTIONS = {
    "w": "向前移动", "s": "向后移动", "a": "向左移动", "d": "向右移动",
    "alt": "呼出鼠标", "f": "交互 / 合击", "space": "跳跃 / 飞行模式提升高度",
    "ctrl": "切换走/跑 / 飞行模式降低高度",
    "1": "切换角色1", "2": "切换角色2", "3": "切换角色3",
    "t": "召唤坐骑 / 坐骑轮盘", "mouse_left": "普攻", "e": "星鸣技 / 开始耕作",
    "r": "星决技", "q": "奇波技能 / 奇波轮盘", "mouse_right": "反制技", "lshift": "冲刺/闪避",
    "m": "地图", "f2": "普罗米利亚游记", "f4": "委托", "f5": "活跃", "f6": "商城",
    "h": "进入/离开家园",
}

# Windows virtual keys for the destinations offered by the game's PC keyCode table.
# Left click and the number row are also needed to restore their original actions.
VK = {
    **{ch: ord(ch.upper()) for ch in ascii_lowercase + digits},
    **{f"f{i}": 0x6F + i for i in range(1, 16)},
    "backspace": 0x08, "delete": 0x2E, "tab": 0x09, "clear": 0x0C, "space": 0x20,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "enter": 0x0D,
    "lshift": 0xA0, "rshift": 0xA1, "lctrl": 0xA2, "rctrl": 0xA3, "lalt": 0xA4,
    "ctrl": 0x11, "alt": 0x12, "menu": 0x5D, "caps_lock": 0x14,
    "[": 0xDB, "]": 0xDD, "\\": 0xDC, "'": 0xDE, "`": 0xC0, ";": 0xBA,
    ",": 0xBC, ".": 0xBE, "-": 0xBD, "=": 0xBB,
    "mouse_left": 0x01, "mouse_right": 0x02, "mouse4": 0x05, "mouse5": 0x06,
}
MOUSE = {"mouse_left": "left", "mouse_right": "right", "mouse4": "x1", "mouse5": "x2"}
DISPLAY = {
    "mouse_left": "Mouse Left", "mouse_right": "Mouse Right", "mouse4": "Mouse 4 (X1)",
    "mouse5": "Mouse 5 (X2)", "lshift": "Left Shift", "rshift": "Right Shift",
    "lctrl": "Left Ctrl", "rctrl": "Right Ctrl", "lalt": "Left Alt", "caps_lock": "Caps Lock",
}
LABEL = {key: DISPLAY.get(key, key.upper() if len(key) == 1 or key.startswith("f") else key.title()) for key in VK}
BY_LABEL = {label: key for key, label in LABEL.items()}
_TARGETS = [LABEL[key] for key in VK if key not in {*digits, "mouse_left", "ctrl", "alt"}]
DEFAULTS = {label: LABEL[key] for key, label in ACTIONS.items()}
GAME_KEYS = ConfigOption(
    "游戏键位", DEFAULTS,
    description="与游戏的控制设置保持一致。鼠标侧键分别标为 X1 和 X2。",
    config_type={label: {"type": "drop_down", "options": list(dict.fromkeys([default, *_TARGETS]))}
                 for label, default in DEFAULTS.items()},
)


def binding(action):
    """Look up an action once at press time. Keep the result until its matching release."""
    config = getattr(og, "global_config", None)
    if config is None or action not in ACTIONS:
        return action
    label = ACTIONS[action]
    value = config.get_config(GAME_KEYS).get(label)
    if value not in GAME_KEYS.config_type[label]["options"]:
        return action
    return BY_LABEL[value]


def tap(task, action, **timing):
    key = binding(action)
    if key in MOUSE and key != action:
        # Rebound gameplay actions need a foreground mouse button, independent of menu clicks.
        return task.click(key=key, **timing)
    if key == "mouse_left":
        return task.click(**timing)
    if key in MOUSE:
        return task.click(key=MOUSE[key], **timing)
    return task.send_key(key, **timing)


def tap_dodge(task):
    return tap(task, "lshift", down_time=0.08)


def press(interaction, physical, *, activate=True):
    if physical in MOUSE:
        button = "left" if physical == "mouse_left" else physical
        if not activate:
            return interaction.mouse_down(key=button, activate=False)
        return interaction.mouse_down(key=button)
    if activate:
        return interaction.send_key_down(physical)
    return interaction.send_key_down(physical, activate=False)


def release(interaction, physical):
    if physical in MOUSE:
        return interaction.mouse_up(key="left" if physical == "mouse_left" else physical)
    return interaction.send_key_up(physical)
