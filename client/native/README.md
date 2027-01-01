# Windows 原生高性能加速组件目录

本目录用于存放拟端电子教室社区版的 **Windows 64 位预编译原生加速组件**，共包含 6 个独立可执行文件：

- `classroom_media.exe`：基于桌面复制与硬件编解码的低延迟画面采集与渲染组件。
- `classroom_netguard.exe`：高性能原生网络过滤与防绕过引擎。
- `classroom_service.exe`：Windows 系统服务级守护与加密通信网关。
- `classroom_session_agent.exe`：用户会话级输入注入、音频采集与光标追踪代理。
- `classroom_xfer.exe`：高速文件收发与局域网点对点中继传输组件。
- `classroom_ui_host.exe`：基于 WebView2 的轻量级学生交互弹窗宿主。

## 获取与部署步骤

为保持源代码仓库精简并明确区分开源代码与闭源组件边界，上述 `.exe` 编译产物不纳入源代码版本库，而是随每个版本免费发布于官方发布页：

1. 前往 [官方发布页](https://github.com/dev44c/niduan-classroom/releases) 下载对应版本的 `niduan-classroom-ce-native-win64.zip`（建议同步下载 `SHA256SUMS.txt` 校验文件完整性）。
2. 将压缩包内的 6 个 `.exe` 文件解压放置于本目录（`client/native/`）。
3. 启动学生端程序后，系统会自动检测并优先启用上述加速组件；若本目录为空，学生端将自动回退至纯 Python 兼容模式运行。

> 若您下载的是发布页提供的学生端开箱即用整合包（`niduan-classroom-ce-client-win64.zip`），该包已预置上述 6 个组件，无需重复下载。

## 许可边界说明

上述 6 个预编译组件属于拟端电子教室（`niduan.org`）的**闭源免费组件**，不受本仓库 AGPL-3.0 协议覆盖。用户可随社区版免费部署使用且无需授权文件，但未经书面授权不得进行逆向工程、反编译、修改或商业再分发。详见根目录 [商业许可说明](../../COMMERCIAL-LICENSE.md)。
