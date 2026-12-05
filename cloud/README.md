# ok-ap 官方云游戏窗口

云模式在独立的 WebView2 窗口中打开官方云游戏。ok-ap 从串流读取 1920 × 1080 的画面，将路线的后台输入直接发送到该窗口。[官方云游戏](https://azurpromilia.manjuu.com/cloudgame/play)

## 从源码启动

1. 在 Windows x64 上准备 Python 3.12、uv、支持 .NET 8 的 SDK、.NET 8 Windows Desktop Runtime 和 Microsoft Edge WebView2 Runtime。
2. 双击仓库根目录的 `start_cloud.cmd`。启动器使用 `uv.lock` 安装 Python 依赖，并按需将宿主编译到 `cache/cloud-host/`。
3. 两个窗口会最小化到任务栏。手动打开「ok-ap · 云蓝色星原」，登录官网并点击「开始游戏」或「继续游戏」。排队结束后，点击游戏内的「开始旅程」。
4. 等角色、队伍和小地图出现，再从任务栏打开「ok-ap · 云游戏」选择任务。路线运行时两个窗口都可以最小化。结束使用时，在官网悬浮菜单选择「退出游戏」以结束串流计时。

首次登录后，会话保存在本机的 `user_data/cloud-browser/`，云模式的任务设置放在 `configs/cloud/`。要沿用已有的云游戏专用 WebView2 目录，先退出占用它的云窗口，再运行以下命令。

```powershell
.\start_cloud.cmd --profile "D:\Games\old-ok-ap\user_data\cloud-browser"
```

## 取帧诊断

运行以下命令后，手动从任务栏打开云窗口并进入游戏。读到第一帧有内容的 1080p 图像后，诊断程序会显示分辨率并关闭本地窗口。已登录的账号可以额外指定 `--enter`，自动点击官网大厅的「继续游戏」。大厅显示「开始游戏」时，需手动开启串流。

```powershell
.\start_cloud.cmd --check --timeout 180
```

诊断窗口关闭后，重新运行 `.\start_cloud.cmd`。如果诊断时指定了 `--profile`，请沿用同一目录。打开任务栏中的云游戏窗口，在官网大厅点击「继续游戏」恢复仍在进行的会话。要结束串流计时，打开游戏画面上的官网悬浮菜单，选择「退出游戏」并确认。

## 实现与兼容范围

- `cloud/host/` 是 Windows Forms 宿主。它通过子进程标准输入输出与 Python 通信。读帧和定点输入都使用官网当前游戏画面的可见矩形，所以页面留边时仍可按游戏坐标点击。登录页、越界点击和被官网控件挡住的点击会被拒绝。
- `src/interaction/cloud_game.py` 将串流转换为 ok-script 使用的 BGR 图像，并实现键盘、点击、滚轮、拖动和相对转向。后台路线不需要移动桌面指针。实际画质取决于官网提供的串流。
- 支持直接读轨的 WebView2 Runtime 按解码帧的到达时间检查画面。官网使用 Canvas，或 Runtime 未提供直接读轨接口时，宿主通过连续采样中的画面变化确认更新。两条路径都只返回能确认在最近 650 毫秒内更新过的图像，静止画面可能暂时取不到帧。
- `main_cloud.py` 和 `cloud/launcher.py` 在专用进程中注册云设备，复用现有的任务、OCR 和模板。依赖系统物理 Shift 钩子的「自动冲刺」在该模式下隐藏。部分小游戏仍要求手动切到游戏窗口。账号登录或切换在官网窗口内完成。
- `cloud/route.py` 在云模式处理串流延迟造成的路点偏差，并通过游戏 HUD 确认需要起飞的坐骑状态。原生客户端继续使用 `main.py` 入口。

## 本机回归测试

使用可交互的 Windows 桌面运行下列命令。测试会编译专用的 WebView2 测试宿主，加载本地固定页面并使用临时浏览器目录。用例覆盖带边距的坐标换算、后台键鼠、窗口焦点、1080p 取帧和视频流中断。

```powershell
$env:OK_AP_CLOUD_TEST = "1"
uv run --locked python -m unittest discover -s tests -p test_cloud_game.py
```
