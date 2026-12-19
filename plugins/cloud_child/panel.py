"""Plugin entry. Importing or opening the page never opens Edge."""

import hashlib
import json
from pathlib import Path

from ok import og
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget


def incompatible(base):
    hashes = json.loads(Path(__file__).with_name("compat.json").read_text(encoding="utf-8"))
    for name, expected in hashes.items():
        path = base / name
        if (
            not path.is_file()
            or hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest().upper() != expected
        ):
            return name
    return None


class CloudPanel(QWidget):
    name = "子会话云游戏"

    def __init__(self):
        super().__init__()
        self.setObjectName("cloudChildDemo")
        self.bridge = None
        self.ui = QVBoxLayout(self)
        self.ui.setContentsMargins(32, 30, 32, 30)
        self.ui.setSpacing(16)
        self.line("官方云游戏 · 子会话", 23, True)
        self.line("Windows 11   /   Microsoft Edge   /   插件 0.2.1 · 适配 v0.11.4", 13)
        self.status = self.line("正在检查兼容性…", 16, True)
        self.line("01   请使用专用子会话，先保存所有工作。连接会关闭子会话中的本地游戏和全部 Edge 窗口。", 15)
        self.line("02   按 F9、点击「启动游戏」或选择「官方云游戏（子会话）」，自动切到子会话并打开 Edge。", 15)
        self.line("03   请自行登录云游戏平台，待「开始游戏」出现后手动点击。进入游戏后手动设置 60 帧。", 15)
        self.quick = QCheckBox("F9 / 启动游戏优先打开子会话云游戏（手动改选其他设备时关闭）")
        self.quick.clicked.connect(self.set_quick)
        self.ui.addWidget(self.quick)
        buttons = QHBoxLayout()
        self.connect_button = QPushButton("连接子会话云游戏")
        self.stop_button = QPushButton("取消连接 / 停止")
        self.toggle = QPushButton("注册设备")
        buttons.addWidget(self.connect_button)
        buttons.addWidget(self.stop_button)
        buttons.addStretch()
        buttons.addWidget(self.toggle)
        self.ui.addLayout(buttons)
        self.ui.addStretch()
        self.connect_button.clicked.connect(self.start)
        self.stop_button.clicked.connect(self.stop)
        self.toggle.clicked.connect(self.switch)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(600)
        self.switch()

    def line(self, text, size, bold=False):
        label = QLabel(text)
        label.setWordWrap(True)
        font = label.font()
        font.setPixelSize(size)
        font.setBold(bold)
        label.setFont(font)
        self.ui.addWidget(label)
        return label

    def switch(self):
        try:
            if self.bridge is not None:
                from .device import busy

                if busy(self.bridge.dm):
                    self.bridge.status = "请先停止任务。"
                elif self.bridge.detach():
                    self.bridge = None
                    self.status.setText("已停用，未修改主程序文件。")
            else:
                conflict = incompatible(Path.cwd())
                if conflict:
                    raise RuntimeError(f"宿主版本不匹配或已有补丁，未注册设备。请检查 {conflict}")
                from .device import Bridge

                bridge = Bridge(og.device_manager)
                bridge.attach()
                self.bridge = bridge
        except Exception as exc:
            self.status.setText(str(exc))
        self.refresh()

    def set_quick(self, enabled):
        if self.bridge:
            self.bridge.options["f9"] = bool(enabled)

    def start(self):
        if self.bridge:
            from .device import KEY

            self.bridge.dm.set_preferred_device(imei=KEY)
            self.refresh()

    def stop(self):
        if self.bridge:
            from .device import busy

            bridge = self.bridge
            if busy(bridge.dm) and bridge.entry["connected"]:
                bridge.status = "请先停止运行中的任务。"
            elif bridge.selected or bridge.lease is not None:
                bridge.selected = False
                bridge.status = "正在停止…"
                bridge.dm.handler.post(bridge.stop, remove_existing=True)
            self.refresh()

    def refresh(self):
        bridge = self.bridge
        self.quick.setEnabled(bool(bridge))
        self.quick.setChecked(bool(bridge and bridge.options.get("f9")))
        self.toggle.setText("停用设备" if bridge else "注册设备")
        self.connect_button.setEnabled(bool(bridge and not bridge.selected and bridge.lease is None))
        self.stop_button.setEnabled(bool(bridge and (bridge.selected or bridge.lease is not None)))
        if bridge:
            self.status.setText(bridge.status)

    def dispose(self):
        self.timer.stop()
        if self.bridge and self.bridge.detach():
            self.bridge = None
