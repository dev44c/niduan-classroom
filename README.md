# 拟端电子教室（社区版）

[官方网站](https://niduan.org) · [English](README.en.md) · [商业许可说明](COMMERCIAL-LICENSE.md) · [贡献者许可协议](CLA.md) · [安全策略](SECURITY.md)

**拟端电子教室（社区版）** 是一款面向学校机房与课堂教学场景的开源免费电子教室管理系统。系统采用 FastAPI 服务端、Vue 3 网页管理台与 Windows 学生端架构，并免费附带预编译的 Windows 原生加速组件。社区版无需任何授权文件，无硬件绑定、无使用时长限制、无商业广告，可直接用于日常机房教学与课堂秩序管理。

---

## 运行界面预览

### 教师端多屏总览与课堂快捷控制
![教师端多屏课堂总览](docs/images/dashboard.png)

### 交互式教学白板与课堂批注
![交互式教学白板](docs/images/whiteboard.png)

---

## 核心功能（社区版永久免费）

### 一、课堂教学与实时交互
- **屏幕广播与广播键鼠**：将教师端画面低延迟广播至学生机，并支持按范围下发键盘与鼠标控制。
- **多屏实时监看**：实时缩略图墙巡查全班屏幕，支持单机放大查看。
- **远程桌面协助**：支持 WebRTC 与 VNC 远程桌面查看与输入控制，便于讲台一对一指导学生。
- **交互式教学白板**：支持网页端板书绘制、画布保存与打开、课堂共享协作。
- **课堂签到与互动**：支持课堂签到座位绑定、随机选人、抢答、投票、数字炸弹与基础文本随堂小测。
- **桌面公告与临时消息**：支持持久桌面公告栏（含已读回执统计）以及定向临时弹窗消息。

### 二、三层机房秩序管控
- **网络管控**：采用全局、班级分组、单设备三层规则继承机制（白名单优先），内置异步 DNS 过滤、HTTPS 关键词扫描与 Windows 防绕过能力。
- **应用与进程管控**：支持三层应用策略规则、策略模板、定时生效计划、实时进程查看与进程保护。
- **文件管控与收发**：支持文件锁定与拦截规则、批量文件下发（支持局域网点对点中继加速）、学生文件收取与远程文件浏览。
- **锁屏与系统控制**：支持锁屏、输入锁、桌面锁、热键屏蔽、音量锁、指定网址推送、批量关机、重启与网络唤醒。

### 三、Windows 原生高性能加速组件（闭源免费提供）
社区版随官方发布页免费提供 6 个 Windows 64 位预编译原生加速组件（组件源代码闭源，编译产物随社区版免费发放；如未部署组件，学生端自动回退至纯 Python 兼容模式）：
- `classroom_media.exe`：基于桌面复制与硬件编解码的低延迟画面采集与渲染组件。
- `classroom_netguard.exe`：高性能原生网络过滤与防绕过引擎。
- `classroom_service.exe`：Windows 系统服务级守护与加密通信网关（未登录桌面亦可托管）。
- `classroom_session_agent.exe`：用户会话级输入注入、音频采集与光标追踪代理。
- `classroom_xfer.exe`：高速文件收发与局域网点对点中继传输组件。
- `classroom_ui_host.exe`：基于 WebView2 的轻量级学生交互弹窗宿主。

### 四、通信安全与跨平台部署
- **Windows 与 Linux 服务端支持**：教师端服务端完整支持部署于 Windows 教师机（局域网本地模式）或 Linux 服务器与云服务器（远程模式），支持 `deployment.mode: remote`、HTTPS 证书配置与防火墙规则管理；学生端支持同时接入局域网本地服务端与远程服务端。
- **端到端加密通信**：服务端与学生端共享同一连接密钥后自动派生社区版会话密钥，提供双向质询认证、防重放校验与加密传输通道。
- **账号登录安全**：首次启动强制修改默认管理员密码，内置登录失败锁定、动态口令、通行密钥与活跃会话管理。
- **审计与备份还原**：完整记录后台操作审计日志，支持客户端日志一键收集、数据手动备份与一致性还原。

---

## 版本功能对比

本仓库开源社区版核心能力。若学校、培训机构或集成商需要多教师分权管理、题库机考与人脸监考、课后作业门户、人工智能辅助教学、积分商城与虚拟宠物、机房批量装机还原、屏幕录像审计或品牌定制，请参阅 [商业许可说明](COMMERCIAL-LICENSE.md) 或访问 [官方网站](https://niduan.org)。

| 能力模块 | 社区版（免费） | 教学增长版 | 智慧校园版 |
|---|:---:|:---:|:---:|
| 屏幕广播 / 多屏监看 / 远程桌面 / 锁屏 / 签到与互动 | 支持 | 支持 | 支持 |
| 网络管控 / 应用进程管控 / 文件管控与收发 / 教学白板 | 支持 | 支持 | 支持 |
| Windows 原生高性能加速组件（6 个核心组件） | 免费预编译产物（闭源） | 支持 | 支持 |
| 服务端部署环境（Windows 本地 / Linux 远程服务器） | 支持 | 支持 | 支持 |
| 账号管理模式 | 单管理员（适合单机房） | 单管理员 | 多教师分班授权与数据隔离 |
| 题库管理 / 在线机考 / 考试锁网模式 | — | 支持 | 支持 |
| 课后作业与家长手机门户 / 学生个人云盘 / 备课课件库 | — | 支持 | 支持 |
| 积分系统 / 积分商城 / 虚拟宠物 / 师生聊天与监管 | — | 支持 | 支持 |
| 课堂在线影院 / 排课表 / 教室大屏教学工作台 | — | 支持 | 支持 |
| 系统写入保护 / 批量装机镜像 / 系统策略下发 | — | — | 支持 |
| 远程命令与交互终端 / 集中自动更新 / 资源与低电量告警 | — | — | 支持 |
| 屏幕录像审计 / 外部网络存储 / 定时自动备份 | — | — | 支持 |
| 独立增值包：人工智能助教与学伴 / 本地人脸监考 / 品牌白标定制 | — | 可按需增购 | 可按需增购 |

---

## 快速开始（无需授权文件）

### 方式一：下载开箱即用发布包（推荐）

前往 [发布页](https://github.com/dev44c/niduan-classroom/releases) 下载对应版本的预构建压缩包，无需预先安装 Python 或 Node.js：

1. **教师端（服务端）**：下载 `niduan-classroom-ce-server-win64.zip`（已内置 Python 运行时与编译好的网页管理台）。解压后复制 `server_config.example.yaml` 为 `server_config.yaml`，修改其中的连接密钥 `secret_key` 与签名密钥 `jwt_secret`，双击 `start_server.bat` 启动，浏览器访问 `http://localhost:8080`。
2. **学生端（Windows）**：下载 `niduan-classroom-ce-client-win64.zip`（已内置 Python 运行时、学生互动界面与全部 6 个预编译原生加速组件）。解压后复制 `client_config.example.yaml` 为 `client_config.yaml`，填写教师端地址与一致的 `secret_key`，双击 `start_client.bat` 测试运行，或以管理员身份运行 `install_service.bat` 注册为 Windows 开机自启系统服务。

### 方式二：从源代码部署（支持 Linux 远程服务器与 Windows）

#### 1. 环境要求
- Python 3.11 及以上版本（服务端完整支持 Linux 与 Windows；学生端完整管控面向 Windows 10 / 11）
- Node.js 20 及以上版本（用于构建前端网页管理台）

#### 2. 在 Linux 服务器或 Windows 上启动服务端

```bash
# 1. 安装服务端精简依赖（Linux 无界面服务器无需安装桌面与图形库）
pip install -r requirements-server.txt

# 2. 构建网页管理台与学生互动界面
cd web
npm install
npm run build
npm run build:student
cd ..

# 3. 复制示例配置
cp server_config.example.yaml server_config.yaml
# 修改 secret_key、jwt_secret 与默认管理员密码；
# 如部署于远程 Linux / 云服务器，建议将 deployment.mode 设为 "remote" 并配置 ssl_certfile / ssl_keyfile 启用 HTTPS

# 4. 启动服务端（默认监听 0.0.0.0:8080，Linux 生产环境可配合 systemd 后台托管）
python3 -m server.app
```

浏览器打开 `http://<服务器地址>:8080`（或已配置的 HTTPS 地址）登录管理台，首次使用默认密码登录后将强制引导修改密码。

#### 3. 连接学生端（Windows）

```bash
# 复制示例配置，填写教师端地址与一致的 secret_key
copy client_config.example.yaml client_config.yaml

# 启动学生端
python main_new.py
```

#### 4. 部署原生加速组件（源码部署推荐）

采用源码方式部署学生端时，可前往 [发布页](https://github.com/dev44c/niduan-classroom/releases) 单独下载 `niduan-classroom-ce-native-win64.zip`（附 `SHA256SUMS.txt` 校验文件），将其中 6 个 `.exe` 文件解压至 `client/native/` 目录。学生端启动后会自动识别并优先启用；若未放置，则自动回退至纯 Python 兼容模式。

---

## 目录结构

```text
niduan-classroom/
├── community_wire.py        # 社区版双向质询认证与加密通信模块
├── frame_codec.py           # 屏幕广播二进制帧编解码模块
├── main_new.py              # 学生端主程序入口
├── watchdog.py              # Windows 服务守护进程
├── server/                  # FastAPI 服务端（接口路由、实时通信、数据库与本地存储）
├── client/                  # Windows 学生端连接器、管控模块与交互窗口（client/native/ 存放预编译加速组件）
├── netguard/                # 网络管控 Python 兼容引擎
├── web/                     # Vue 3 网页管理台与学生互动界面源码
├── docs/images/             # 运行界面预览图片
└── tests/                   # 社区版核心自动化测试用例
```

---

## 开源许可、平滑升级与社区贡献

- **开源协议**：本仓库全部源代码采用 **GNU Affero General Public License v3.0（AGPL-3.0）** 协议发布，完整英文原文见 [LICENSE](LICENSE)。
- **商业授权**：如需免除 AGPL-3.0 开源义务、进行闭源二次开发或品牌定制，或采购商业版闭源功能模块，请参阅 [商业许可说明](COMMERCIAL-LICENSE.md)，访问 [官方网站](https://niduan.org) / [预约实景演示](https://niduan.org/contact)，或发送邮件至 `contact@niduan.org`。
- **从社区版平滑升级至商业版**：在社区版管理台「系统设置 → 备份与还原」导出完整备份压缩包（包含设备分组、学生名单、网络/应用/文件规则、白板、考勤历史与 `server_config.yaml`）；部署商业版服务端并导入正式授权文件后，在商业版「备份与还原」一键导入该备份包，再升级学生端程序即可完整承接全部历史数据与配置。
- **参与贡献**：欢迎提交问题反馈与代码合并请求；提交代码前请先阅读并同意 [贡献者许可协议](CLA.md)。
