# Niduan Classroom Control (Community Edition)

[Official Website](https://niduan.org) · [简体中文](README.md) · [Commercial Licensing](COMMERCIAL-LICENSE.en.md) · [CLA](CLA.en.md) · [Security Policy](SECURITY.en.md)

**Niduan Classroom Control Community Edition** is a self-hosted, open-source classroom management and Windows computer-lab control system built with **FastAPI**, **Vue 3**, **Python**, and free prebuilt **Windows C++20 native accelerators**.

It runs out of the box with **zero license files, zero hardware binding, zero time limits, and zero ads**.

---

## Screenshots

### Teacher Multi-Screen Dashboard & Classroom Controls
![Teacher Dashboard](docs/images/dashboard.png)

### Interactive Teaching Whiteboard
![Teaching Whiteboard](docs/images/whiteboard.png)

---

## Included in Community Edition (Free under AGPL-3.0)

- **Teaching & Classroom Control**: Screen broadcasting (with broadcast keyboard and mouse control), live multi-screen watch wall, remote desktop assistance (WebRTC and VNC), screen/input/desktop/hotkey locking, classroom check-in and attendance, rollcall and interactive random pick / polls / quick-answer / number-bomb / basic text quizzes, web whiteboard with sharing, persistent announcements, and instant messages.
- **Three-Layer Computer-Lab Governance**:
  - **NetGuard**: Three-layer (`global -> group -> device`) allowlist-first DNS and HTTPS domain/keyword filtering with Windows anti-bypass enforcement.
  - **Application & Process Control**: Three-layer app policies, templates, schedules, live process list, and process protection.
  - **File Control & Transfer**: File lock and interception rules, bulk file dispatch (with LAN peer-to-peer relay acceleration), file submission collection, and remote file browsing.
  - **System Controls**: Volume lock, push URLs and bookmarks, shutdown, reboot, and Wake-on-LAN.
- **Prebuilt Windows C++20 Native Accelerators (Freeware Binaries)**: Six standalone compiled helper executables (`classroom_media.exe`, `classroom_netguard.exe`, `classroom_service.exe`, `classroom_session_agent.exe`, `classroom_xfer.exe`, `classroom_ui_host.exe`) are distributed free of charge via [GitHub Releases](https://github.com/dev44c/niduan-classroom/releases). Source code for these native components remains closed; when extracted into `client/native/`, the client enables them automatically and falls back cleanly to pure Python if absent.
- **Cross-Platform Server & Security**: Runs on both Windows workstations (LAN local mode) and remote Linux / cloud servers (`deployment.mode: remote` with HTTPS/TLS), with dual-connection client support; mutual challenge-response authentication with AES-256-GCM and HMAC-SHA256 transport encryption derived automatically from the shared `secret_key`, mandatory default admin password change on first login, TOTP/Passkey/session management, audit logs, client log collection, and manual backup/restore.

For multi-teacher role-based access control, online exams and local face proctoring, homework parent portal, AI teaching assistant and student companion, gamified points shop and virtual pets, UWF/WinPE/WinRE lab imaging, screen recording audit, or OEM commercial licensing, see [COMMERCIAL-LICENSE.en.md](COMMERCIAL-LICENSE.en.md).

---

## Quick Start

### Option A: Ready-to-Run Windows Packages (Recommended)

Download prebuilt packages directly from [GitHub Releases](https://github.com/dev44c/niduan-classroom/releases) (no Python or Node.js installation required):

- **Server (`niduan-classroom-ce-server-win64.zip`)**: Bundles the Python runtime and prebuilt Vue 3 web console. Copy `server_config.example.yaml` to `server_config.yaml`, configure `secret_key` and `jwt_secret`, and run `start_server.bat`. Open `http://localhost:8080` in your browser.
- **Windows Client (`niduan-classroom-ce-client-win64.zip`)**: Bundles the Python runtime, student interaction UI, and all six prebuilt C++20 native accelerators. Copy `client_config.example.yaml` to `client_config.yaml`, configure the server address and matching `secret_key`, then run `start_client.bat` or run `install_service.bat` as Administrator to install the Windows service.

### Option B: Deploy from Source (Linux Remote Server & Windows)

```bash
# 1. Install server-only dependencies (headless Linux servers need no GUI libraries)
pip install -r requirements-server.txt

# 2. Build the Vue 3 web console and student interaction UI
cd web && npm install && npm run build && npm run build:student && cd ..

# 3. Configure and start the server (default: http://0.0.0.0:8080)
# For remote Linux / cloud deployments, set deployment.mode to "remote" and configure HTTPS certificates.
cp server_config.example.yaml server_config.yaml
python3 -m server.app

# 4. Configure and start the Windows student client (matching secret_key)
copy client_config.example.yaml client_config.yaml
python main_new.py
```

For source deployments on Windows, download `niduan-classroom-ce-native-win64.zip` from [GitHub Releases](https://github.com/dev44c/niduan-classroom/releases) and extract the six `.exe` files into `client/native/`.

---

## Licensing & Upgrading to Commercial Editions

- **License**: Repository source code is dual-licensed under **GNU AGPL-3.0** ([LICENSE](LICENSE)) and commercial licensing ([COMMERCIAL-LICENSE.en.md](COMMERCIAL-LICENSE.en.md)). Contributions require agreement to [CLA.en.md](CLA.en.md).
- **Upgrading to Commercial Edition**: Export a full backup ZIP from **Backup & Restore** in Community Edition, install the Commercial server with your issued `license.lic`, import the backup ZIP in Commercial **Backup & Restore** (preserving devices, classes, students, NetGuard/app/file policies, whiteboards, attendance, and `server_config.yaml`), and upgrade student clients to the Commercial build.
- **Contact**: Official website [https://niduan.org](https://niduan.org) · [Book a Demo](https://niduan.org/contact) · `contact@niduan.org`.
