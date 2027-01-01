# Dual Licensing & Commercial Editions

**Niduan Classroom Control Community Edition** source code in this repository is licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0)** (see [LICENSE](LICENSE)).

## 1. Open-Source Code (AGPL-3.0) & Freeware Native Accelerators

### Open-Source Code
All source code published in this repository (FastAPI server, Vue 3 web console, Python student client, and Python NetGuard engine) is licensed under **GNU AGPL-3.0**. Under AGPL-3.0, schools, computer labs, training centers, and individual users may freely download, deploy, modify, and use Community Edition at no cost, provided that:

- Any distributed modified versions, or modified versions accessed remotely over a network, remain licensed under AGPL-3.0 with corresponding source code made available.
- Original copyright notices and license texts are preserved intact.

### Prebuilt Windows C++20 Accelerator Binaries (Proprietary Freeware)
The six optional Windows 64-bit helper executables (`classroom_media.exe`, `classroom_netguard.exe`, `classroom_service.exe`, `classroom_session_agent.exe`, `classroom_xfer.exe`, `classroom_ui_host.exe`) distributed free of charge via official [GitHub Releases](https://github.com/dev44c/niduan-classroom/releases) are closed-source proprietary freeware owned by Niduan Classroom (`niduan.org`) and are not covered by AGPL-3.0.

These executables operate strictly as independent operating-system processes communicating with the open-source client over local inter-process interfaces (with automatic pure-Python fallback when absent). You may deploy and use the official binaries free of charge with Community Edition without a license file; reverse engineering, decompilation, modification, or unauthorized commercial redistribution is prohibited.

## 2. Commercial License & Closed-Source Editions

Contact us for a **Commercial License** (which exempts you from AGPL-3.0 copyleft obligations and unlocks closed-source modules) if you require any of the following:

- **Proprietary Modification & OEM White-Labeling**: Closed-source derivative works, custom branding, channel integration, or hardware pre-installation.
- **Edu Pro Edition**: Everything in Community Edition plus shared Question Bank, Online Exams and Exam Network Lock Mode, Homework & Parent Mobile Portal, Student Personal Drive, Lesson Prep & Courseware Library, Recurring Class Schedules, Points & Shop (virtual pets, desktop effects, dynamic wallpapers), Teacher-Student Chat & Moderation, Classroom Cinema, and Bigscreen Teaching Workbench.
- **School Enterprise Edition**: Everything in Edu Pro plus Multi-Teacher Role-Based Access Control and Class Isolation, Unified Write Filter (UWF), WinPE Boot & OS Install Recipes, WinRE Customization, Windows System Policy Enforcement, Remote Command & Interactive Terminal, Central Auto-Updater, Resource & Battery Alerts, Screen Recording Audit, External WebDAV Storage, and Scheduled Automated Backups.
- **Commercial Add-On Packs**:
  - **AI Learning & Analytics Pack**: AI Teaching Assistant, Code Sandbox, Knowledge Mastery Analytics, Interactive Thinking Challenges, and Student Companion Advisor.
  - **Proctored Exam Pack**: Local Face Liveness & Identity Verification and Real-Time Screen Audit Streaming.
  - **OEM & Channel Partner Program**: Brand lock, offline/online signed licensing, and centralized revocation management.

## 3. Upgrading from Community Edition to Commercial Edition

All core data (devices, classes, admin credentials/MFA/Passkeys, student roster and passwords, whiteboards, three-layer NetGuard/app/file policies, attendance/interaction history, announcements, bookmarks, and `server_config.yaml`) migrates cleanly via the built-in backup/restore workflow:

1. In Community Edition (**Backup & Restore**), export a full backup ZIP covering all domains (including `server_config`).
2. Deploy the Commercial Edition server and place your issued `license.lic` in the server root directory.
3. Start the Commercial server to initialize the full commercial database schema, import the Community Edition backup ZIP via **Backup & Restore**, and restart the server.
4. Upgrade student machines to the Commercial Edition client package with matching server address and `secret_key`.

## 4. Contact

- Official Website: [https://niduan.org](https://niduan.org)
- Demo Booking & Commercial Licensing Inquiry: [https://niduan.org/contact](https://niduan.org/contact)
- Email: `contact@niduan.org` (Business hours: Mon–Fri 08:30–18:00 CST)
