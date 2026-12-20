# ok-ap Linux 使用说明

本文档说明在 Linux（X11 / Wayland + XWayland）环境下安装、配置、启动与测试
`ok-ap` 的方法。接口与配置键的权威定义见
[`docs/INTERFACE_LINUX.md`](./INTERFACE_LINUX.md)，所有可调参数默认值集中存放
在`src/platform/config.py`。

## 1. 环境要求

- 操作系统：Linux x86_64（已在 Fedora 44 / X11 & XWayland 验证）
- Python：3.12（推荐使用 `uv` 管理虚拟环境）
- 系统共享库：`libX11.so.6`、`libXext.so.6`、`libXtst.so.6`、`libXrandr.so.2`
  （常见发行版安装桌面环境后已预装）
- 可选组件：
    - `pactl`（PipeWire / PulseAudio）：支持后台自动静音游戏音频流
    - Chromium 内核浏览器（Chrome / Chromium / Microsoft Edge / Brave）：用于
      官方云游戏模式

## 2. 安装与依赖同步

```bash
uv sync
```

`pyproject.toml` 已通过 `[tool.uv] override-dependencies` 屏蔽与
`python-xlib==0.33`冲突的 `python3-xlib==0.15`，`uv sync` 即可完成全部依赖安装
，无需修改 `.venv` 内任何第三方包源码。

## 3. 权限配置（非 root 运行）

`ok-ap` 在 Linux 下无需 root 启动；要启用虚拟设备输入（`uinput`）与物理按键监
听（`evdev`，用于 `F11` 全局热键及触发任务），建议配置普通用户权限：

1. 将当前用户加入 `input` 组（重新登录后生效）：

    ```bash
    sudo usermod -aG input "$USER"
    ```

2. 允许 `input` 组读写 `/dev/uinput`（可选，未配置时输入后端会自动降级到
   `xtest`）：

    ```bash
    echo 'KERNEL=="uinput", GROUP="input", MODE="0660",' \
      'OPTIONS+="static_node=uinput"' \
      | sudo tee /etc/udev/rules.d/99-ok-ap-uinput.rules
    sudo udevadm control --reload-rules && sudo udevadm trigger /dev/uinput
    ```

若当前环境无 `/dev/uinput` 或 `/dev/input/event*` 权限，程序会记录警告并自动降
级，不会导致启动崩溃。

## 4. 启动方式

```bash
# 标准 GUI 启动（自动处理 DISPLAY / XAUTHORITY / QT_QPA_PLATFORM）
./run_linux.sh

# 调试模式启动
./run_linux.sh --debug

# 官方云游戏模式启动
./run_linux.sh --cloud
```

支持透传原生框架参数（例如 `-t <任务>`、`-h` 无头模式、`--resize 1920x1080`）
。

## 5. 常用环境变量

完整配置键与默认值见 [`docs/INTERFACE_LINUX.md`](./INTERFACE_LINUX.md) §2 与
`src/platform/config.py`：

| 环境变量 | 说明 |
|---|---|
| `OK_AP_LINUX_INPUT` | 输入后端模式：`auto`（默认，Wine 窗口优先 `wine` 桥，否则 `uinput` / `xtest`）、`wine`、`uinput`、`xtest` |
| `OK_AP_WINE_BRIDGE_EXE` | 覆盖 `wine_bridge.exe` 路径（默认 `src/platform/wine_bridge/bin/wine_bridge.exe`） |
| `OK_AP_WINE_BG_SHIM` | 覆盖 `libwine_bg_shim.so` 路径（默认 `src/platform/wine_bridge/bin/libwine_bg_shim.so`） |
| `WINE_BG_SHIM_FLAG` | 后台垫片热开关标志文件路径（默认 `/tmp/ok-ap-wine-bg.flag`；删除文件即恢复纯手玩） |
| `OK_AP_WINE_BIN` | 显式指定用于启动 `wine_bridge.exe` 的 `wine` 可执行文件路径 |
| `OK_AP_CLOUD_BROWSER` | 指定云游戏使用的 Chromium 内核浏览器路径或命令名（优先于默认候选列表） |
| `OK_AP_SECRET_KEY_PATH` | 工坊凭证加密主密钥文件路径（默认存放在 `~/.config/ok-ap/secret.key`，权限强制 `0600`） |
| `DISPLAY` / `XAUTHORITY` | X11 / XWayland 显示地址与认证文件（`run_linux.sh` 会自动探测 XWayland auth） |
| `QT_QPA_PLATFORM` | Qt 平台插件（GUI 默认 `xcb`，无头测试默认 `offscreen`） |

## 6. 运行测试

```bash
# 运行全量测试套件（跨平台 + Linux 专项；Windows 独占用例自动条件跳过）
./run_tests.sh

# 仅运行 Linux 平台专项测试
./run_tests.sh tests.test_linux_platform -v
```

`run_tests.sh` 默认使用 `QT_QPA_PLATFORM=offscreen` 与
`OK_AP_LINUX_INPUT=xtest`，并使用临时工坊密钥路径，不会影响正在运行的真实桌面
会话或本地凭据。

## 7. 已知差异与限制

- **Windows 子会话（ChildSession）**：仅限 Windows，Linux 下自动禁用（
  `child_session_config` 置为 `None`）。
- **捕获后端**：Linux 默认使用 `X11Shm`（XShm 共享内存抓帧，不可用时自动回退
  `XGetImage`），兼容 Wine / Proton 下的游戏窗口。
- **凭证存储**：Linux 工坊登录令牌使用 AES-256-GCM 绑定 origin 作为 AAD 加密存
  储（替代 Windows DPAPI）。
- **原生 Wayland 扩展**：未来如需接入 PipeWire Portal 抓帧或 libei 输入，可按
  [`docs/INTERFACE_LINUX.md`](./INTERFACE_LINUX.md) §5 扩展点直接注册，无需改
  动上层任务。

## 8. Wine 内真后台模式（零抢焦点 / 零动真光标）

对运行在 Wine / Proton 下的游戏窗口，`src/platform/wine_bridge/` 提供了纯 Go
`wine_bridge.exe`与 `LD_PRELOAD` Xlib 垫片 `libwine_bg_shim.so`（契约见
[`docs/INTERFACE_LINUX.md`](./INTERFACE_LINUX.md) §1.9）：

```bash
# 1. 手动编译（run_linux.sh 在检测到产物缺失时也会自动调用）
./src/platform/wine_bridge/build.sh

# 2. 启动游戏时挂上垫片与热开关文件（保留完整 Proton/DXVK 环境）
touch /tmp/ok-ap-wine-bg.flag
LD_PRELOAD="$PWD/src/platform/wine_bridge/bin/libwine_bg_shim.so" \
WINE_BG_SHIM_FLAG=/tmp/ok-ap-wine-bg.flag \
/data/AzurPromilia/run-azur-promilia.sh

# 3. 切回纯手玩时只需删除开关文件（无需重启游戏）
rm -f /tmp/ok-ap-wine-bg.flag
```

`ok-ap` 在 `auto`（默认）或 `OK_AP_LINUX_INPUT=wine` 模式下会自动从目标游戏
`/proc/<pid>/environ` 读取 `WINEPREFIX` 与垫片变量，将 `wine_bridge.exe` 接入
同一`wineserver`，不经过 Wayland 输入栈。
