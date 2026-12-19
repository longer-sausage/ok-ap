# 官方云游戏（子会话）

适用于 OK-AP v0.11.4 中国区 Windows 版。
在 OK 空闲时按 F9，插件会在专用 Windows 子会话中打开 Edge 和官方大厅。
云游戏与同一子会话内的 PC 游戏互斥。

## 构建与安装

在仓库根目录用 Python 3.12 构建插件：

```powershell
python scripts/release/package_cloud_child.py dist
(Get-FileHash -Algorithm SHA256 .\dist\OKAP-CloudChild-Plugin-0.2.1.zip).Hash
```

本版 ZIP 的 SHA-256 为
`FBEEE6F3C09A858D595A425F65B0937D440D18F3F2A870D58982A2AA050767BB`。

包内有插件清单、兼容清单和四个 Python 模块。
安装前请自行检查来源、源码和压缩包完整性。

1. 完全退出 OK。将旧版 `cloud_child` 移出 `ok_import` 备份。
2. 从官方启动器所在目录进入 `data\apps\ok-ap\working\ok_import`。
   将整个 ZIP 解压至此，确认存在 `cloud_child\manifest.json`。
3. 启动 OK，在「子会话云游戏」页查看注册状态。

## 使用

1. 启用 Windows 11 子会话，在标准程序目录安装 Microsoft Edge。
   请先保存工作。确认后，插件会关闭该子会话内的 PC 游戏和全部 Edge 窗口。
2. 选择「官方云游戏（子会话）」，或在 OK 空闲时按一次 F9。
   手动改选其他设备后，请在插件页重新勾选 F9 选项。
3. 冷启动时，请在 OK 原生密码框中**亲自输入 Windows 账户密码**。
   对话框按宿主规则保存凭据。取消后，本次启动结束。
   同一个已登录的 Windows 子会话可复用。
4. 请自行登录云游戏平台。大厅显示「开始游戏」后可手动进入。
   进入后手动设为 **60 FPS**。连接后 F9 恢复任务启动或暂停功能。
5. 停止 OK 任务，在平台内结束串流并核实计时或计费状态。
   点插件的「取消连接 / 停止」。显示「已断开」后可按 F9 重连。
6. 移除时先停止连接、退出 OK，再将插件文件夹移出 `ok_import`。

## 兼容性与验证

插件依赖 v0.11.4 的设备列表、F9 控制器和子会话助手接口。
宿主升级后若提示文件不匹配，请等待适配版本再启用。

0.2.0 已在 v0.11.4 实机验证 F9 冷启动、手动 Windows 登录、
1920×1080 大厅识别、停止、再次 F9 重连和再次停止。
两次停止后，该子会话的 Edge 进程均归零。实测止于大厅。

0.2.1 收紧了 Edge 安装路径和窗口程序名检查，并支持可复现打包。
以下离线测试覆盖归档导入、登录取消、会话复用和 Edge 识别：

```powershell
python -m unittest tests.test_cloud_child_plugin -v
```
