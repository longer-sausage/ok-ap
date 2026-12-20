# ok-ap Linux 移植接口契约（INTERFACE_LINUX）

> 本文档是 `ok-ap` Linux 移植层的唯一语义权威。所有可调参数数值仅存放在
> `src/platform/config.py`，本文档只定义键名、签名、行为语义与异常契约，不抄写
> 具体数值。
> 代码与测试注释引用本文件时仅写指针（例如 `# 见 docs/INTERFACE_LINUX.md §2`）
> 。

---

## 1. 挂载与接入契约

### 1.1 启动引导与框架热补丁（`src/patches/linux_patch.py`）

- 路径：`src/patches/linux_patch.py`
- 公开入口：
    - `install_linux_patch() -> bool`
        - 行为：在 `sys.platform == "linux"` 时幂等安装 Linux 兼容层并返回
          `True`；在非 Linux 平台无副作用返回 `False`。
        - 必须由 `main.py`、`main_debug.py`、`main_cloud.py`、`src/config.py`
          在导入`ok` 或 `cloud` 之前调用。
        - 严禁污染全局 `ctypes.windll`（`hasattr(ctypes, "windll")` 在 Linux
          上必须保持`False`）。
        - 通过定向 `sys.meta_path` 加载拦截器仅为 `ok.ui.qt.shell.run_bar`、
          `ok.ui.qt.debug.diagnosis_page`、`ok.ui.qt.debug.OverlayWidget`、
          `ok.ui.qt.tasks.RecordScript`、`ok.device.capture_methods.browser`、
          `ok.device.capture_methods.windows_graphics` 注入模块局部的 Linux 适
          配对象，不得修改`.venv` 内 `ok-script` 源码，也不得将 `win32gui` /
          `win32con` 注入全局`sys.modules`。
        - 挂载以下框架接入点：
            1. `ok.util.window._native_backend` → 返回 `LinuxWindowBackend`。
            2. `ok.device.capture_methods.HwndWindow`、
         `ok.device.capture_methods.BrowserCaptureMethod`、
         `ok.device.capture_methods.BrowserWindowAdapter` 与
         `ok.device.DeviceManager` 对应引用 → Linux 实现。
            3. `ok.device.capture_methods.update_capture_method` 与
         `ok.device.DeviceManager.update_capture_method` →
         `linux_update_capture_method`。
            4. `ok.device.DeviceManager.DeviceManager.__init__` → Linux 下保留
         `app_config["windows"]` 配置（不再置 `None`），并将
         `child_session_config`置为 `None`。
            5. `ok.core.start_controller.is_admin` → Linux 下返回 `True`（允许
         `input` 组普通用户无需 root 启动）。
            6. `ok.util.process.kill_exe` → Linux 下同时按 `/proc/<pid>/exe`
         与`/proc/<pid>/cmdline`（兼容 Wine/Proton 路径）匹配进程。

### 1.2 平台总入口（`src/platform/__init__.py`）

- 路径：`src/platform/__init__.py`
- 导出常量：
    - `IS_LINUX: bool`
    - `IS_WINDOWS: bool`
    - `IS_WAYLAND: bool`

### 1.3 X11 / XWayland 窗口与抓帧后端（`src/platform/linux_x11.py`）

- 路径：`src/platform/linux_x11.py`
- 依赖：仅使用 `ctypes` 动态加载系统 `libX11.so.6`、`libXext.so.6`、
  `libXtst.so.6`、`libXrandr.so.2`、`libc.so.6`（不依赖易冲突的 `python-xlib`
  / `python3-xlib`）。
- 公开函数与类：
    - `resolve_x11_env(display_name: str | None = None) -> tuple[str, str | None]`
    - 行为：自动解析 `DISPLAY` 与 `XAUTHORITY`；当 `XAUTHORITY` 未设置时扫描
      `/run/user/<uid>/.mutter-Xwaylandauth.*`（取最新 mtime）或
      `$HOME/.Xauthority`。
    - `process_exe_candidates(pid: int) -> tuple[str, str, str]`
    - 行为：读取 `/proc/<pid>/cmdline`、`/proc/<pid>/exe`、`/proc/<pid>/comm`
      ，返回`(exe_basename, full_path, cmdline_str)`；对 Wine/Proton 进程（如
      `C:\...\AzurPromilia.exe`）提取 Windows 路径基名作为 `exe_basename`。进
      程不可读时返回`("", "", "")`，不抛异常。
    - `class X11Backend`:
    - `__init__(self, display_name: str | None = None)`：建立 X11 连接，所有
      `ctypes` 函数必须显式声明 `argtypes` 与 `restype`。无法连接时抛出
      `RuntimeError`。
    - `close(self) -> None`：幂等关闭连接并释放资源。
    - `screen_size(self) -> tuple[int, int]`：返回主屏幕 `(width, height)`。
    - `get_monitors(self) -> list[tuple[int, int, int, int]]`：通过 XRandR 获
      取显示器边界 `[(left, top, right, bottom), ...]`，不可用时回退至
      `(0, 0, screen_w, screen_h)`。
    - `list_windows(self) -> list[X11WindowInfo]`：遍历顶层及子窗口（优先
      `_NET_CLIENT_LIST`，必要时补充 `XQueryTree`），返回可见或有效的窗口信息
      列表。
    - `is_window(self, wid: int) -> bool`
    - `is_window_visible(self, wid: int) -> bool`
    - `is_window_iconic(self, wid: int) -> bool`：检查
      `WM_STATE == IconicState` 或 `_NET_WM_STATE_HIDDEN`。
    - `is_wine_window(self, wid: int) -> bool`：检查 `_WINE_HWND_STYLE` 属性或
      Wine/Proton 进程特征。
    - `get_window_title(self, wid: int) -> str`：优先 `_NET_WM_NAME`（UTF-8）
      ，回退`WM_NAME`。
    - `get_window_class(self, wid: int) -> tuple[str, str]`：返回
      `(res_name, res_class)`。
    - `get_window_pid(self, wid: int) -> int`：读取 `_NET_WM_PID`，缺失返回
      `0`。
    - `get_window_bounds(self, wid: int)`
      `-> tuple[int, int, int, int, int, int, float]`
      ：返回
      `(x, y, window_width, window_height, client_width, client_height, scaling)`
      ；无效窗口返回 `(0, 0, 0, 0, 0, 0, 1.0)`。
    - `get_client_rect(self, wid: int) -> tuple[int, int, int, int]`：返回
      `(0, 0, width, height)`。
    - `client_to_screen(self, wid: int, point: tuple[int, int]) -> tuple[int, int]`
    - `screen_to_client(self, wid: int, point: tuple[int, int]) -> tuple[int, int]`
    - `get_foreground_window(self) -> int`：读取根窗口 `_NET_ACTIVE_WINDOW`，
      回退`XGetInputFocus`。
    - `activate_window(self, wid: int) -> bool`：发送 `_NET_ACTIVE_WINDOW`
      ClientMessage，调用 `XMapRaised` 与 `XSetInputFocus`。
    - `resize_window(self, wid: int, width: int, height: int) -> bool`
    - `show_title_bar(self, wid: int) -> bool` /
      `hide_title_bar(self, wid: int) -> tuple[int, int] | None`
    - `get_cursor_pos(self) -> tuple[int, int]`
    - `window_from_point(self, x: int, y: int) -> int`
    - `find_hwnd(self, title, exe_names, frame_width=0, frame_height=0,`
      `player_id=-1, class_name=None, selected_hwnd=0, top_hwnd_class=None,`
      `last_hwnd=0) -> tuple[str | None, int, str | None, int, int, int, int, list]`
        - 匹配规则：对 `exe_names` 不区分大小写匹配 `exe_basename`；当目标
        为 Wine/Proton 窗口且`class_name` 为 Windows 常见类名（如
        `UnityWndClass`）时，允许凭 `exe_names` 匹配而不因 X11
        `WM_CLASS` 差异误拒；支持 `title` 正则或子串匹配与
        `selected_hwnd` / `last_hwnd` 优先。
    - `xtest_key(self, key_name: str, down: bool) -> bool`
    - `xtest_button(self, button: int, down: bool) -> bool`
    - `xtest_motion_abs(self, x: int, y: int) -> bool`
    - `xtest_motion_rel(self, dx: int, dy: int) -> bool`
    - `class X11ShmGrabber`:
    - `__init__(self, backend: X11Backend | None = None)`
    - `grab(self, wid: int, x=0, y=0, width=0, height=0)`
      `-> np.ndarray | None`
        - 行为：优先使用 `XShmGetImage`（尺寸变更自动重建 SHM 段，分配后立
        刻 `IPC_RMID` 防泄漏），SHM 不可用时自动回退 `XGetImage`；返回
        `dtype=uint8`、形状 `(H, W, 3)` 的连续 BGR `np.ndarray`；窗口无
        效或宽高 ≤ 0 返回 `None`。
    - `close(self) -> None`：幂等卸载 SHM 并释放 `XImage` 与共享内存。
    - `get_pid_mute(pid: int) -> int` /
      `set_pid_mute(pid: int, muted: bool | int) -> bool`
    - 行为：通过 PipeWire/PulseAudio（`pactl`）查询/设置指定 `pid` 音频流静音
      ；无音频服务或无流时安全返回`0` / `False`，不抛异常。
    - `get_default_x11_backend() -> X11Backend`：进程级单例访问（带线程锁）。

### 1.4 键鼠输入后端（`src/platform/linux_uinput.py`）

- 路径：`src/platform/linux_uinput.py`
- 公开符号：
    - `UINPUT_NAME_PREFIX: str`（值见 `src/platform/config.py`，用于被
      `linux_evdev.py` 过滤自注入设备）
    - `KEY_TO_EVDEV: dict[str, int]`：覆盖 `src/interaction/key_mapping.py` 中
      `KEYS` 全部逻辑键名到 `evdev.ecodes.KEY_*` 的完整映射。
    - `resolve_evdev_code(key: str) -> int`：规范化键名并解析 Linux keycode；
      不支持的键抛出`ValueError`。
    - `class LinuxInputBackend`:
    - `__init__(self, x11: X11Backend | None = None, *, mode: str | None = None)`
        - `mode` 取值见 `src/platform/config.py`（`auto` / `uinput` /
        `xtest`）；`auto` 下优先检查 `/dev/uinput` 可读写，可用则懒创建
        uinput 虚拟键盘、相对鼠标、绝对指针设备，否则回退 `xtest`。
    - `backend_name` 属性：`str`（`"uinput"` 或 `"xtest"`）。
    - `key_down(self, key: str) -> bool` / `key_up(self, key: str) -> bool`
    - `mouse_move_rel(self, dx: int, dy: int) -> bool`
    - `mouse_move_abs(self, x: int, y: int,`
      `screen_size: tuple[int, int] | None = None) -> bool`
    - `mouse_down(self, button: str = "left") -> bool` /
      `mouse_up(self, button: str = "left") -> bool`
        - `button` 仅接受 `"left"` / `"right"` / `"middle"`，否则抛
        `ValueError`。
    - `mouse_wheel(self, delta: int) -> bool`
    - `release_all(self) -> None`：释放所有当前按下的键与鼠标按键。
    - `close(self) -> None`：释放按键并销毁虚拟设备（同时注册 `atexit` 兜底）
      。
    - `get_linux_input(x11: X11Backend | None = None) -> LinuxInputBackend`

### 1.5 物理键盘监听与全局热键（`src/platform/linux_evdev.py`）

- 路径：`src/platform/linux_evdev.py`
- 公开符号：
    - `EVDEV_TO_VK: dict[int, int]` 与
      `VK_TO_EVDEV: dict[int, tuple[int, ...]]`（含左右 Shift/Ctrl/Alt 与通用
      Shift/Ctrl/Alt 映射）。
    - `is_self_injected_device(name: str) -> bool`：判断设备名是否属于
      `UINPUT_NAME_PREFIX`。
    - `class PhysicalKeyEvent`（dataclass）：`code: int`, `vk: int`,
      `name: str`, `down: bool`, `timestamp: float`, `device_name: str`。
    - `class LinuxKeyMonitor`:
    - `__init__(self, *, auto_start: bool = False)`
    - `start(self) -> None` / `stop(self) -> None`（幂等、线程安全）。
    - `subscribe(self, callback: Callable[[PhysicalKeyEvent], None])`
      `-> Callable[[], None]`：注册物理按键回调并返回取消函数。
    - `feed_event(self, code: int, value: int,`
      `device_name: str = "physical") -> None`
      ：处理单个 evdev 事件（`value == 1` 按下、`value == 0` 抬起、
      `value == 2` 忽略或透传状态；自注入设备名直接忽略），便于单元测试与离线
      重放。
    - `get_async_key_state(self, vk_or_name: int | str) -> int`：返回与 Win32
      `GetAsyncKeyState` 兼容的位掩码（当前按下置 `0x8000`，自上次查询以来曾按
      下置 `0x0001` 并清零该latch 位）。
    - `register_hotkey(self, hotkey_id: int, modifiers: int, vk: int) -> bool`
      ：注册全局热键（`modifiers` 位定义与 Win32 `RegisterHotKey` 兼容：
      `0x0001=Alt`, `0x0002=Ctrl`, `0x0004=Shift`）。
    - `unregister_hotkey(self, hotkey_id: int) -> bool`
    - `poll_hotkey(self) -> int | None`：非阻塞弹出最近触发的 `hotkey_id`，无
      事件返回 `None`。
    - `get_key_monitor() -> LinuxKeyMonitor`

### 1.6 `ok-script` Linux 适配对象（`src/platform/linux_ok_backend.py`）

- 路径：`src/platform/linux_ok_backend.py`
- 公开符号：
    - `class LinuxWindowBackend`：实现 `ok.util.window.NATIVE_WINDOW_API` 的全
      部符号（含 `find_hwnd`, `find_all_visible_windows`, `get_window_bounds`,
      `is_foreground_window`, `is_window_minimized`, `get_exe_by_hwnd`,
      `sort_hwnds_top_to_bottom`, `expand_clickable_hwnds`,
      `find_overlay_hwnds`, `show_title_bar`, `hide_title_bar`,
      `set_window_style`, `resize_window`, `enum_child_windows`,
      `windows_graphics_available`, `WINDOWS_BUILD_NUMBER`）。
    - `class LinuxHwndWindow`：完整实现
      `ok.device.capture_methods.hwnd_window.HwndWindow` 契约，包括几何轮询线
      程、`bring_to_front()`、`is_foreground()`、`do_update_window_size()`、
      `try_resize_to()`、`enforce_size()`、`report_frame_size()`、
      `check_enforced_size()`、`get_abs_cords()`、`get_capture_origin()`、
      `get_top_window_cords()`、`capture_target_signature`、`hwnd_title`、
      `handle_mute()`、`stop()`。
    - `class X11ShmCaptureMethod(BaseWindowsCaptureMethod)`：
    - `name = "X11Shm"`
    - `frame_timestamp` 属性：返回最近一帧抓帧时刻的 `time.perf_counter()`（或
      `None`）。
    - `do_get_frame()`：通过 `X11ShmGrabber` 抓帧，记录 `frame_timestamp`，返
      回`(H, W, 3)` BGR `np.ndarray` 或 `None`。
    - `close()`：释放 `X11ShmGrabber`。
    - `linux_update_capture_method(config, capture_method, hwnd,`
      `exit_event=None, selected_method=None) -> BaseWindowsCaptureMethod | None`

### 1.7 跨平台凭证加密（`src/platform/crypto.py`）

- 路径：`src/platform/crypto.py`
- 公开函数：
    - `protect_secret(plaintext: bytes, entropy: bytes, *,`
      `description: str = "OK-AP", key_path: Path | None = None) -> bytes`
    - `unprotect_secret(ciphertext: bytes, entropy: bytes, *,`
      `key_path: Path | None = None) -> bytes`
    - 行为：Windows 沿用 `win32crypt.CryptProtectData/CryptUnprotectData`；
      Linux使用 `cryptography` AES-GCM 绑定 `entropy` 作为 AAD，密钥存放于
      `key_path`（默认见`src/platform/config.py`，权限强制 `0o600`）；
      `entropy` 不匹配或密文被篡改时抛出`ValueError`。

### 1.8 平台统一窗口与输入门面（`src/platform/window.py`）

- 路径：`src/platform/window.py`
- 为 `ok-ap` 上层业务（`game_window.py`、`runtime_mixin.py`、
  `flash_defense.py`、`navigation.py`、`auto_*_task.py`、`cloud/browser.py`、
  `cloud/launcher.py`）提供统一跨平台函数：
    - `get_foreground_window() -> int`
    - `is_window(hwnd: int) -> bool`
    - `is_window_visible(hwnd: int) -> bool`
    - `is_window_iconic(hwnd: int) -> bool`
    - `activate_window(hwnd: int) -> bool`
    - `find_window_by_class(class_name: str) -> int | None`
    - `find_child_window_by_class(parent_hwnd: int, class_name: str) -> int`
    - `find_windows_by_pid(pid: int, *, class_name: str | None = None) -> list[int]`
    - `get_async_key_state(vk_or_name: int | str) -> int`
    - `show_window_no_activate(hwnd: int) -> bool`

### 1.9 Wine 内真后台输入桥接（`src/platform/linux_wine_bridge.py`）

- 路径：`src/platform/linux_wine_bridge.py`
- 原生产物（源码位于 `src/platform/wine_bridge/`，构建产物 `bin/` 被
  `.gitignore` 忽略）：
    - `src/platform/wine_bridge/cmd/bridge/main.go` →
      `src/platform/wine_bridge/bin/wine_bridge.exe`（纯 Go 标准库，零 CGO /
      mingw依赖）
    - `src/platform/wine_bridge/wine_bg_shim.c` →
      `src/platform/wine_bridge/bin/libwine_bg_shim.so`（拦截 `winex11.so` 导
      入的`XCheckIfEvent`、`XCheckTypedWindowEvent`、`XWindowEvent`、
      `XGetInputFocus`、`XSetInputFocus`、
      `XGetWindowProperty(_NET_ACTIVE_WINDOW)`、`XWarpPointer`、`XGrabPointer`
      、`XUngrabPointer`，通过 `WINE_BG_SHIM_FLAG` 或`WINE_BG_SHIM_ALWAYS=1`
      控制热开关）
    - `src/platform/wine_bridge/build.sh`
- 本机回环 TCP JSON 行协议命令（`127.0.0.1:0`，`READY <port>` 握手）：
    - `ping` → `{ok, pid, fg, cursor}`
    - `list_windows` →
      `{ok, windows: [{hwnd, title, class, pid, x, y, width, height}]}`
    - `key_down` / `key_up`（`vk`, `scan`, `extended`）→
      `SendInput(INPUT_KEYBOARD)`（`scan == 0` 时桥内自动调用
      `MapVirtualKeyW(vk, 0)`）
    - `mouse_move_abs`（`x`, `y`）→ `SetCursorPos(x, y)`
    - `mouse_move_rel`（`dx`, `dy`, `steps`, `delay_ms`）→
      `SendInput(INPUT_MOUSE, MOUSEEVENTF_MOVE)`
    - `post_mouse_down` / `post_mouse_up`（`hwnd`, `x`, `y`, `button`）→
      `PostMessageW(WM_MOUSEMOVE + WM_L/RBUTTONDOWN/UP)`
    - `mouse_down` / `mouse_up`（`button`）→ `SendInput(INPUT_MOUSE)`
    - `mouse_wheel`（`delta`）→ `SendInput(INPUT_MOUSE, MOUSEEVENTF_WHEEL)`
    - `focus`（`hwnd`）→ `AttachThreadInput` + `BringWindowToTop` +
      `SetForegroundWindow`（在挂接 `libwine_bg_shim.so` 时仅恢复 `wineserver`
      内部前台，不触发 X11/Wayland 抢焦点）
    - `quit` → 干净退出（严禁对游戏 prefix 调用 `wineserver -k`）
- 公开函数与类：
    - `read_proc_environ(pid: int) -> dict[str, str]`
    - `detect_wine_binary(game_env: dict[str, str], pid: int = 0) -> str | None`
      ：优先 `OK_AP_WINE_BIN`，其次从 `WINEDLLPATH` 中 `/lib/wine` 推导
      `<tool>/files/bin/wine`，最后回退 `/proc/<pid>/exe` 同级 `bin/wine` 或
      `shutil.which("wine")`。
    - `detect_shim_env(game_env: dict[str, str], pid: int = 0) -> dict[str, str]`
      ：当目标游戏进程环境或 `/proc/<pid>/maps` 加载了 `libwine_bg_shim.so` 时
      透传`LD_PRELOAD`、`WINE_BG_SHIM_FLAG`、`WINE_BG_SHIM_ALWAYS`、
      `WINE_BG_SHIM_LOG`，确保桥进程内 `SetCursorPos` 同样不移动真桌面光标。
    - `resolve_win32_vk(key_name: str) -> tuple[int, bool]`：复用
      `src/interaction/key_mapping.py` 的 `KEYS` / `normalize_key`，返回
      `(vk, is_extended)`；不支持的键抛出 `ValueError`。
    - `split_mouse_rel_steps(dx: int, dy: int, requested_steps: int = 1,`
      `max_step: int = ...) -> int`
      ：保证单步增量不超过 `WINE_MOUSE_REL_MAX_STEP`，避免 Wine 默认鼠标加速放
      大。
    - `class WineBridgeBackend`：线程安全（`RLock`），按
      `(linux_pid, WINEPREFIX)` 懒启动并绑定 `wid -> hwnd`，注册 `atexit` 发送
      `quit`；提供 `attach`、`is_attached`、`is_wine_foreground`、
      `focus_window`、`get_cursor_pos`、`client_to_screen`、`get_client_rect`
      、`get_client_crop`、`key_down`、`key_up`、`mouse_move_abs`、
      `mouse_move_rel`、`post_mouse_down`、`post_mouse_up`、`mouse_down`、
      `mouse_up`、`mouse_wheel`、`release_all`、`close`。
    - `is_attached(wid: int) -> bool`：判断桥进程已连接且当前已绑定 `wid`。
    - `get_client_rect(wid: int, *,`
      `x11_bounds: tuple[int, int, int, int] | None = None)`
      `-> tuple[int, int, int, int] | None`
      ：返回 Wine 客户区屏幕坐标 `(cx, cy, cw, ch)`，按 X11 窗口边界快照缓存（
      窗口未移动/未缩放时稳态零 RPC，边界变化自动刷新 `list_windows` 并同步
      `_client_origins`）。
    - `get_client_crop(wid: int, x11_bounds: tuple[int, int, int, int])`
      `-> tuple[int, int, int, int] | None`
      ：计算相对 X11 窗口左上角的有效裁剪区 `(ox, oy, cw, ch)`；若越界或尺寸无
      效则返回 `None`。
    - `get_wine_bridge(x11=None) -> WineBridgeBackend`
    - `resolve_wine_bridge_for_window(wid: int, x11=None)`
      `-> WineBridgeBackend | None`
      ：在 `DEFAULT_INPUT_BACKEND` 为 `uinput` / `xtest` 或窗口非 Wine 或缺少
      `wine_bridge.exe` 时返回 `None`；当默认桥已连接且 `is_attached(wid)` 为
      `True` 时直接走快路径返回（零 `/proc` 读取、零 RPC）；`auto` 模式下若附
      加失败平滑回退至 `uinput`。
- 零抢焦点前台与客户区对齐语义：
    - `src/interaction/mouse.py` 的 `ensure_foreground(hwnd)` 在 Linux 上优先
      查`bridge.is_wine_foreground(hwnd)`，命中即直接返回 `True`（不调用 X11
      `activate_window`）。
    - `require_pointer_target(hwnd, point)` 在 `bridge` 激活时改用
      `bridge.is_wine_foreground(hwnd)` 与 `bridge.get_cursor_pos()` 校验，不
      依赖可能停留在 Wayland 其他窗口上的桌面真光标。
    - `LinuxWindowBackend.get_window_bounds`、
      `LinuxHwndWindow.do_update_window_size`、
      `X11ShmCaptureMethod.do_get_frame` 与 `_LinuxWin32GuiProxy`（
      `GetClientRect` / `ClientToScreen` / `ScreenToClient`）对齐 Wine 真实客
      户区（剔除 Wine 窗口模式内置标题栏与边框）；`GetWindowRect` 保留 X11 外
      框边界。
    - `LinuxWindowBackend.is_foreground_window`、
      `LinuxHwndWindow.is_foreground` 与 `LinuxHwndWindow.bring_to_front` 优先
      尊重 `bridge.is_wine_foreground(wid)` 与 `bridge.focus_window(wid)`，避
      免在真后台模式下错误判失焦或触发 X11 抢焦点。

---

## 2. 配置契约

所有可调参数集中在 `src/platform/config.py`（单一真相源），支持通过环境变量覆
盖：

| 配置键 | 含义 | 读取方 | 环境变量覆盖 |
|---|---|---|---|
| `UINPUT_NAME_PREFIX` | 本工具创建的虚拟 uinput 设备名前缀（用于物理监听去重） | `linux_uinput.py`, `linux_evdev.py` | — |
| `DEFAULT_INPUT_BACKEND` | 默认输入后端模式（`auto` / `wine` / `uinput` / `xtest`） | `linux_uinput.py`, `linux_wine_bridge.py` | `OK_AP_LINUX_INPUT` |
| `DEFAULT_CAPTURE_METHODS` | Linux 窗口默认抓帧顺序列表 | `src/config.py`, `linux_ok_backend.py` | — |
| `UINPUT_ABS_MAX` | 绝对指针设备逻辑坐标最大值 | `linux_uinput.py` | — |
| `UINPUT_CREATE_SETTLE_SECONDS` | 虚拟设备创建后等待内核就绪的时长 | `linux_uinput.py` | — |
| `FOCUS_ACTIVATE_TIMEOUT_SECONDS` | 激活窗口等待前台生效超时 | `mouse.py`, `linux_ok_backend.py` | — |
| `FOCUS_POLL_INTERVAL_SECONDS` | 前台轮询步长 | `mouse.py`, `linux_ok_backend.py` | — |
| `FOCUS_SETTLE_DELAY_SECONDS` | 首次切前台后等待 Unity 接管输入的稳定时长 | `mouse.py` | — |
| `WINDOW_POLL_INTERVAL_SECONDS` | `LinuxHwndWindow` 后台窗口几何轮询间隔 | `linux_ok_backend.py` | — |
| `EVDEV_RESCAN_INTERVAL_SECONDS` | 物理键盘热插拔扫描间隔 | `linux_evdev.py` | — |
| `MONITOR_BOUNDARY_TOLERANCE_PX` | 窗口位置合法性检查边界容差 | `linux_ok_backend.py` | — |
| `SECRET_KEY_REL_PATH` | Linux 凭证主密钥相对 `~/.config` 路径 | `crypto.py` | `OK_AP_SECRET_KEY_PATH` |
| `LINUX_BROWSER_CANDIDATES` | Linux 云游戏 Chromium 内核浏览器候选命令/路径元组 | `cloud/browser.py` | `OK_AP_CLOUD_BROWSER` |
| `WINE_BYPASS_CLASS_NAMES` | Wine/Proton 窗口下允许凭 exe 放行的 Win32 类名集合 | `linux_x11.py` | — |
| `WINE_BRIDGE_DIR` | Wine 桥接源码与构建目录路径 | `linux_wine_bridge.py` | — |
| `WINE_BRIDGE_EXE_PATH` | `wine_bridge.exe` 默认路径 | `linux_wine_bridge.py` | `OK_AP_WINE_BRIDGE_EXE` |
| `WINE_BG_SHIM_SO_PATH` | `libwine_bg_shim.so` 默认路径 | `linux_wine_bridge.py` | `OK_AP_WINE_BG_SHIM` |
| `WINE_BG_SHIM_FLAG_PATH` | 后台垫片热开关标志文件路径 | `linux_wine_bridge.py` | `WINE_BG_SHIM_FLAG` |
| `WINE_BRIDGE_STARTUP_TIMEOUT_SECONDS` | `wine_bridge.exe` 启动等待 `READY` 超时 | `linux_wine_bridge.py` | — |
| `WINE_BRIDGE_RPC_TIMEOUT_SECONDS` | 单次 JSON-RPC 请求超时 | `linux_wine_bridge.py` | — |
| `WINE_MOUSE_REL_MAX_STEP` | 相对鼠标移动单步上限（避开 Wine 加速阈值） | `linux_wine_bridge.py` | — |
| `WINE_CLICK_CURSOR_SETTLE_SECONDS` | `SetCursorPos` 后投递 `PostMessageW` 点击前的等待时长 | `game_interaction.py` | — |
| `WINE_FOCUS_SETTLE_SECONDS` | `focus_window` 恢复 Wine 内部前台后的稳定等待时长 | `mouse.py` | — |
| `WINE_BRIDGE_PING_CACHE_SECONDS` | `is_wine_foreground` 的 `ping` 短缓存时长 | `linux_wine_bridge.py` | — |

---

## 3. 数据结构 Schema

### 3.1 `X11WindowInfo`（`src/platform/linux_x11.py`）

```python
@dataclass(frozen=True)
class X11WindowInfo:
    wid: int
    title: str
    wm_class: tuple[str, str]
    pid: int
    exe_name: str
    exe_full_path: str
    x: int
    y: int
    width: int
    height: int
    visible: bool
    iconic: bool
    is_wine: bool
```

### 3.2 `PhysicalKeyEvent`（`src/platform/linux_evdev.py`）

```python
@dataclass(frozen=True)
class PhysicalKeyEvent:
    code: int
    vk: int
    name: str
    down: bool
    timestamp: float
    device_name: str
```

### 3.3 Linux 凭证密文格式（`src/platform/crypto.py`）

- 二进制头：`b"OKAP1"`（5 字节版本魔数）+ `12 字节随机 nonce` +
  `AES-256-GCM 密文与 16 字节 tag`（AAD绑定 `entropy`）。

---

## 4. 日志与输出契约

- 所有平台模块统一使用 `ok.Logger.get_logger(__name__)`（若在无 `ok` 环境中测
  试则自动回退标准库`logging.getLogger(__name__)`）。
- 权限或能力降级（如 `/dev/uinput` 不可写自动切 `xtest`、`/dev/input/event*`
  不可读、XShm 不可用切`XGetImage`、无 PipeWire 跳过静音）仅记录 `WARNING` /
  `INFO` 日志，不得导致启动崩溃。
- `X11ShmCaptureMethod` 异常时返回 `None` 或抛出
  `ok.task.exceptions.CaptureException`，与 Windows 捕获后端一致。
- 凭证密钥或明文 token 严禁写入日志。

---

## 5. 扩展点契约

- 新增抓帧后端（例如未来接入 Wayland PipeWire Portal）：继承
  `ok.device.capture_methods.base.BaseWindowsCaptureMethod`，实现
  `do_get_frame()`、`frame_timestamp`、`close()`，并在
  `linux_update_capture_method` 的方法分发列表中注册名称，无需修改上层任务。
- 新增输入后端（例如未来接入 Wayland libei / xdg-desktop-portal RemoteDesktop
  ）：实现`LinuxInputBackend` 相同方法集并在 `DEFAULT_INPUT_BACKEND` 工厂中注
  册。
- 新增物理按键触发任务：直接调用 `get_key_monitor().subscribe(cb)` 并在
  `stop()` 调用返回的取消函数；无需关心底层 `evdev` 与自注入过滤细节。

---

## 6. 验证记录

> 实测完成后由验收阶段回填命令、结果与日期。

- **阶段 1（核心适配层）**：`src/platform` 单元与 `ruff` 检查通过。
- **阶段 2（主干集成与 GUI 烟雾）**：
    - Linux 专项及关联回归单元测试通过，`ruff` / `ty` / `rumdl` 检查通过。
    - Linux 无 `WINDIR` 环境变量下启动 `WindowChoiceApp` Qt6 主窗（`1200×800`
      ）正常显示并优雅退出。
    - Wine / Proton 实机验证：XShm 连续抓帧 + OpenVINO OCR 正常识别，后台桥接
      下 `2560×1440` 客户区对齐、输入全程不抢焦点且不移动真实鼠标。
