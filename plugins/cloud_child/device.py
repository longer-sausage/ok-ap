"""Attach only to the current WindowDevices instance. No source or settings edits."""

from pathlib import Path

from ok import og
from ok.child_session import win_api
from ok.core.events import communicate
from ok.core.notifications import alert_error
from ok.util.config import Config
from PySide6.QtCore import QThread
from PySide6.QtWidgets import QApplication, QMessageBox

from cloud.launcher import WindowDevices

from .backend import ChildSessionCloud
from .lease import Lease, process_list

# EventBus registers these signals on each instance at runtime.
_devices_updated = communicate.adb_devices  # ty: ignore[missing-attribute]
_connect_session = communicate.child_session_connect  # ty: ignore[missing-attribute]
_overlay_changed = communicate.overlay_source_changed  # ty: ignore[missing-attribute]
_select_tab = communicate.tab  # ty: ignore[missing-attribute]

KEY = "browser_child"
LABEL = "官方云游戏（子会话）"


def confirm():
    app = QApplication.instance()
    if app is None or QThread.currentThread() != app.thread():
        return False
    return (
        QMessageBox.question(
            None,
            LABEL,
            "请先保存工作。连接将关闭该子会话内的本地游戏和所有 Edge 窗口。"
            "仅使用专用子会话。确认后记住独占选择；检测到已有游戏或 Edge 时仍会提示。进入云游戏后请手动设为 60 帧。是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        == QMessageBox.StandardButton.Yes
    )


def controller():
    return getattr(getattr(og, "app", None), "start_controller", None)


def busy(dm):
    exe = dm.executor
    return bool(
        getattr(controller(), "starting", False)
        or (exe and (not exe.paused or exe.current_task or exe.current_job or exe.exclusive_owner))
    )


class CloudDevices(WindowDevices):
    _cc: "Bridge"

    @property
    def cloud_selected(self):
        return self._cc.selected or super().cloud_selected

    def get_preferred_device(self):
        if self._cc.selected:
            return self._cc.entry
        return super().get_preferred_device()

    def update_browser_device(self):
        super().update_browser_device()
        self.device_dict[KEY] = self._cc.entry

    def set_preferred_device(self, imei=None, index=-1):
        if index != -1:
            imei = self.get_devices()[index]["imei"]
        bridge = self._cc
        if index != -1 and imei != KEY and not bridge.selected and not busy(self):
            bridge.options["f9"] = False
        if imei == KEY or bridge.selected:
            if imei is None or (imei == KEY and bridge.selected):
                return
            if busy(self):
                alert_error("请先停止当前任务。")
                _devices_updated.emit(True)
                return
            if imei == KEY:
                if not bridge.approve() or busy(self):
                    _devices_updated.emit(True)
                    return
                if not bridge.confirm_windows_login():
                    _devices_updated.emit(True)
                    return
                bridge.prepare_login()
                bridge.options["f9"] = True
                bridge.selected = True
                _select_tab.emit("child_session")
                bridge.status = "等待子会话连接"
                _devices_updated.emit(True)
                self.start()
                return
            bridge.options["f9"] = False
            bridge.selected = False
            # The plugin selection is transient. Re-selecting the previous device
            # otherwise wouldn't start a refresh because its config is unchanged.
            same = self.config.get("preferred") == imei
            super().set_preferred_device(imei=imei)
            if same:
                self.start()
            return
        super().set_preferred_device(imei=imei)

    def _report_child_session_window(self, pc_device):
        if not self._cc.selected and self._cc.lease is None:
            return super()._report_child_session_window(pc_device)

    def do_start(self, notify=True):
        with self._switch:
            bridge = self._cc
            if self._closed:
                return
            if not bridge.selected:
                if bridge.release():
                    return super().do_start(notify=notify)
                alert_error(bridge.status)
                return
            try:
                bridge.connect()
            except Exception as exc:
                bridge.selected = False
                if bridge.release():
                    bridge.status = str(exc)
                if getattr(controller(), "starting", False):
                    raise RuntimeError(bridge.status) from exc
                alert_error(bridge.status)
            finally:
                if notify:
                    _devices_updated.emit(True)

    def stop_hwnd(self):
        bridge = self._cc
        if not bridge.selected and bridge.lease is None:
            return super().stop_hwnd()
        bridge.selected = False
        with self._switch:
            if not bridge.release():
                alert_error(bridge.status)
        _devices_updated.emit(True)

    def close(self):
        self._cc.selected = False
        with self._switch:
            try:
                self._cc.release()
            finally:
                self._cc.restore_login()
                super().close()


class Bridge:
    def __init__(self, dm):
        self.dm = dm
        self.ctl = controller()
        self.start_hook = None
        self.login_hook = None
        self.options = {"f9": True, "confirmed": False}
        if self.ctl is not None:
            self.options = Config("cloud_child_demo", self.options.copy())
        self._get = dm.config.get
        self._override = None
        self.selected = False
        self.lease = self.cloud = None
        self.status = "已就绪，在游戏窗口列表选择子会话云游戏"
        self.entry = {
            "imei": KEY,
            "nick": LABEL,
            "device": "browser",
            "width": 1920,
            "height": 1080,
            "resolution": "1920x1080",
            "connected": False,
        }

    def approve(self):
        if self.options.get("confirmed") is True:
            try:
                session = win_api.child_session_id()
                if session is None:
                    return True
                report = process_list(session)
                if report["complete"] and not report["processes"]:
                    return True
            except Exception:
                pass
        if not confirm():
            return False
        self.options["confirmed"] = True
        return True

    def confirm_windows_login(self):
        tab = getattr(getattr(og, "main_window", None), "child_session_tab", None)
        app = QApplication.instance()
        if tab is None or app is None or QThread.currentThread() != app.thread() or tab._disposed:
            self.status = "需要在 OK 主窗口内连接子会话。"
            return False
        if tab.view.is_connected and tab._logged_in:
            return True
        if tab._starting or tab._asking_password or tab.view.is_connected:
            self.status = "请先在子会话页完成正在进行的 Windows 登录。"
            return False
        # The stock password dialog saves the user's input for start_session().
        # Show it before any RDP or agent request, including when OK has saved credentials.
        tab._asking_password = True
        try:
            if tab._ask_password() is None or tab._disposed:
                self.status = "已取消 Windows 登录。"
                return False
        except Exception:
            self.status = "OK 无法完成密码输入，请检查子会话页。"
            alert_error(self.status)
            return False
        finally:
            tab._asking_password = False
        return True

    def prepare_login(self):
        # The stock tab calls this method on both Connected and LoginComplete.
        # The latter runs with the signed-in user ready for the stock launcher.
        tab = getattr(getattr(og, "main_window", None), "child_session_tab", None)
        if tab is None or self.login_hook is not None:
            return
        original = tab._start_agent_launcher
        local = vars(tab).get("_start_agent_launcher")

        def after_login():
            if self.selected and not tab._logged_in:
                return
            return original()

        tab._start_agent_launcher = after_login
        self.login_hook = (tab, after_login, local)

    def restore_login(self):
        if self.login_hook is None:
            return
        tab, hook, local = self.login_hook
        if vars(tab).get("_start_agent_launcher") is hook:
            if local is None:
                del tab._start_agent_launcher
            else:
                tab._start_agent_launcher = local
        self.login_hook = None

    def hook_start(self):
        ctl = self.ctl
        if ctl is None:
            return
        original = ctl.start
        self.original_start = original
        self.had_start = "start" in vars(ctl)

        def start(task=None, exit_after=False):
            app = QApplication.instance()
            interactive = app is not None and QThread.currentThread() == app.thread()
            if (
                interactive
                and task is None
                and not exit_after
                and self.options.get("f9")
                and not busy(self.dm)
                and not self.entry["connected"]
            ):
                if self.selected or self.lease is not None:
                    _select_tab.emit("child_session")
                else:
                    self.dm.set_preferred_device(imei=KEY)
                return
            return original(task, exit_after)

        self.start_hook = start
        ctl.start = start

    def unhook_start(self):
        if self.start_hook is not None and self.ctl.start is self.start_hook:
            if self.had_start:
                self.ctl.start = self.original_start
            else:
                del self.ctl.start
        self.start_hook = None

    def attach(self):
        dm = self.dm
        if type(dm) is not WindowDevices or KEY in dm.device_dict or hasattr(dm, "_cc"):
            raise RuntimeError("已有同类后端或设备管理器不兼容，未重复注册。")
        if not dm._switch.acquire(blocking=False):
            raise RuntimeError("设备正在刷新，请稍后重试。")
        try:
            dm._cc = self
            dm.__class__ = CloudDevices
            dm.device_dict[KEY] = self.entry
            # The stock picker reads Config.get directly. Keep the on-disk
            # preference intact: JSON serialization still sees the original dict.
            if hasattr(dm.config, "__dict__") and "get" not in vars(dm.config):

                def preferred(key, default=None):
                    if self.selected and key == "preferred":
                        return KEY
                    return self._get(key, default)

                dm.config.get = self._override = preferred
            self.hook_start()
        except Exception:
            self.unhook_start()
            dm.device_dict.pop(KEY, None)
            if self._override is not None and dm.config.get is self._override:
                del dm.config.get
            dm.__class__ = WindowDevices
            del dm._cc
            raise
        finally:
            dm._switch.release()
        _devices_updated.emit(True)

    def cancelled(self):
        ctl = controller()
        event = getattr(ctl, "_cancel_requested", None)
        return (
            not self.selected
            or self.dm.exit_event.is_set()
            or self.dm._closed
            or bool(getattr(ctl, "starting", False) and event and event.is_set())
        )

    def check(self):
        if self.cancelled():
            raise RuntimeError("已取消子会话连接。")

    def connect(self):
        dm = self.dm
        self.check()
        if self.cloud is not None:
            if self.cloud.connected():
                return
            raise RuntimeError("云游戏已断开，请重新选择子会话设备。")
        if self.lease is not None:
            raise RuntimeError("上次清理未完成，请重试停止。")
        client = dm.child_session_client()
        self.lease = Lease(client)
        self.lease.acquire()
        if client.try_call("ping") is None:
            self.status = "正在连接，若 Windows 提示登录，请在子会话页完成验证"
            _connect_session.emit()
            ready = client.wait_until_reachable(180, dm.exit_event, self.cancelled)
            self.check()
            if not ready:
                raise RuntimeError("子会话未就绪，请检查 Windows 登录提示，完成登录后按 F9 重试。")
        self.lease.bind()
        self.check()
        profile = Path.cwd() / "cache" / "edge-child-session"
        profile.mkdir(parents=True, exist_ok=True)
        dm._disconnect_cloud()
        if dm.interaction is not None:
            dm.interaction.on_destroy()
            dm.interaction = None
        dm._leave_child_session()
        if dm.hwnd_window is not None:
            dm.hwnd_window.stop()
            dm.hwnd_window = None
        if dm.capture_method is not None:
            dm.capture_method.close()
            dm.capture_method = None
        _overlay_changed.emit()
        self.cloud = ChildSessionCloud(self.lease, profile, dm.exit_event)
        capture, interaction = self.cloud.connect(self.check)
        self.check()
        dm.capture_method, dm.interaction, dm.hwnd_window = capture, interaction, self.cloud.window
        self.entry["connected"] = True
        self.status = "Edge 已连接，请自行登录后点击「开始游戏」，再手动设为 60 帧"

    def release(self):
        if self.cloud is not None:
            if not self.cloud.disconnect():
                self.status = "清理未完成，请确认原子会话仍在线，再重试停止。"
                return False
            self.dm.capture_method = self.dm.interaction = self.dm.hwnd_window = None
            self.cloud = None
        if self.lease is not None:
            self.lease.release()
            self.lease = None
        self.entry["connected"] = False
        self.status = "已断开"
        return True

    def stop(self):
        with self.dm._switch:
            if not self.selected:
                self.release()
        _devices_updated.emit(True)

    def detach(self):
        dm = self.dm
        if getattr(dm, "_cc", None) is not self:
            return True
        self.selected = False
        if not dm._switch.acquire(blocking=False):
            self.status = "正在结束连接，请稍后重试停用。"
            return False
        try:
            if not self.release():
                return False
            self.restore_login()
            self.unhook_start()
            dm.device_dict.pop(KEY, None)
            if self._override is not None and dm.config.get is self._override:
                del dm.config.get
            dm.__class__ = WindowDevices
            del dm._cc
        finally:
            dm._switch.release()
        _devices_updated.emit(True)
        return True
