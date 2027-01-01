"""服务端进程重启支持。

WebUI 点击重启 → POST /api/system/restart → 这里完成:
  1. supervisor 探测 (decide self-managed vs supervised path)
  2. 写 restart_state.json (保存重启所需 argv/cwd/env/port)
  3. 调度 _perform_restart: 广播 will_restart → 等待 1.5s → 视情况 spawn helper → os._exit

instance_id 在 app 启动时生成 (init_restart_state),用于前端确认"真的重启了
新进程",而不是同一个进程还活着。
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import socket
import sys
import time
from pathlib import Path
from typing import Optional, Tuple

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
#  Supervisor 探测
# ---------------------------------------------------------------------------

SupervisorKind = str  # 'systemd' | 'nssm' | 'scm' | 'schtasks' | 'docker' | 'supervisord' | 'pm2' | 'bt-panel' | 'none'

# 这些 supervisor 会在子进程退出后自动重启,所以重启路径只需要"干净退出"
_AUTO_RELAUNCHING_SUPERVISORS = {"systemd", "nssm", "scm", "supervisord", "pm2", "bt-panel", "windows-managed"}

# systemd Restart= 策略中,能在"非零退出码"(我们统一以 exit(42) 退出)后真正把进程
# 拉起来的集合。注意:
#   - on-abnormal / on-abort / on-watchdog 只对信号 / 超时 / 看门狗生效,不含普通非零退出码;
#   - on-success 只在退出码 0 时拉起(我们是 42,不适用);
#   - no 从不拉起。
# 所以对 exit(42) 而言,只有 always / on-failure 会真正拉起。
_SYSTEMD_RELAUNCH_POLICIES = {"always", "on-failure"}


def _detect_systemd_unit_name() -> str:
    """从 /proc/self/cgroup 里抽出当前进程的 systemd unit 名,失败返回空串。

    cgroup 路径通常是 /system.slice/<name>.service (cgroup v1) 或
    /system.slice/<name>.service/... (cgroup v2)。
    """
    try:
        with open("/proc/self/cgroup", "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                # 每行: hierarchy-ID:controller-list:cgroup-path
                parts = line.strip().split(":", 2)
                path = parts[-1] if parts else ""
                # 找最后一个 .service 段
                for seg in reversed(path.split("/")):
                    if seg.endswith(".service"):
                        return seg
    except Exception:
        pass
    return ""


def _detect_systemd_restart_policy(unit_name: str) -> str:
    """调 systemctl show 拿 Restart= 设置,失败返回空串。"""
    if not unit_name:
        return ""
    try:
        import subprocess

        result = subprocess.run(
            ["systemctl", "show", unit_name, "--property=Restart", "--value"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if result.returncode == 0:
            return (result.stdout or "").strip()
    except Exception:
        pass
    return ""


def is_auto_relaunching(kind: SupervisorKind) -> bool:
    """该 supervisor 是否会在进程退出后自动拉起(仅按 kind 判断,不看 systemd 策略)。"""
    return kind in _AUTO_RELAUNCHING_SUPERVISORS


def systemd_relaunches_on_exit(policy: str) -> bool:
    """给定 systemd 的 Restart= 值,判断它是否会在我们 exit(42) 后自动拉起进程。

    我们退出码固定为 42(非零、非信号),所以只有 always / on-failure 会真的拉起。
    读不到策略(空串)时返回 False,保守回退到 helper。
    """
    return (policy or "").strip().lower() in _SYSTEMD_RELAUNCH_POLICIES


def will_supervisor_relaunch(kind: SupervisorKind, systemd_policy: Optional[str] = None) -> bool:
    """判断该 supervisor 是否会在进程 exit(42) 后把它真正拉回来。

    与 is_auto_relaunching 的区别:对 systemd 会进一步看 Restart= 策略。

    宝塔面板(btpanel.service)这类"把 server 当子进程拉起"的部署,子进程继承了
    systemd 的 INVOCATION_ID/JOURNAL_STREAM 且 cgroup 落在 btpanel.service 里,
    detect_supervisor 会误判成 systemd。但其 Restart=no 并不会拉起我们这个孙子进程,
    若仍走"干净退出等 systemd 拉起"的路,进程退出后就死透了。这里对 systemd 强制
    校验 Restart= 策略,策略不拉起(no/on-success/on-abnormal/...)或读不到时返回
    False,让 perform_restart 回退到自托管 helper。

    systemd_policy 仅用于测试注入;None 时实时探测当前进程的 unit + Restart=。
    """
    if kind == "systemd":
        policy = systemd_policy
        if policy is None:
            unit = _detect_systemd_unit_name()
            policy = _detect_systemd_restart_policy(unit) if unit else ""
        return systemd_relaunches_on_exit(policy)
    return kind in _AUTO_RELAUNCHING_SUPERVISORS


def detect_supervisor() -> Tuple[SupervisorKind, str]:
    """探测当前进程的 supervisor。返回 (kind, hint_text)。

    探测策略:
      - Linux: INVOCATION_ID / JOURNAL_STREAM (systemd) → /.dockerenv (docker)
               → SUPERVISOR_ENABLED (supervisord) → PM2_HOME (pm2)
               → 父进程名 (supervisord / pm2 / bt-panel)
      - Windows: 父进程链中含 nssm.exe / services.exe (scm 服务)
                 → 含 svchost.exe 且任务计划名 (schtasks)
                 → 否则视为 none
    """
    # ===== Linux =====
    if os.name != "nt":
        if os.environ.get("INVOCATION_ID") or os.environ.get("JOURNAL_STREAM"):
            # 进一步读 unit 名 + Restart= 配置,提前给出更具体的提示
            unit = _detect_systemd_unit_name()
            policy = _detect_systemd_restart_policy(unit) if unit else ""
            # 读到了策略但它不会拉起我们的 exit(42)(no/on-success/on-abnormal/...)→ 明确告警
            if policy and not systemd_relaunches_on_exit(policy):
                return (
                    "systemd",
                    f"检测到 systemd 托管 (unit={unit or 'unknown'}),但 Restart={policy or 'no'} "
                    f"不会在进程退出后拉起!请编辑 unit 改为 Restart=on-failure 或 Restart=always,"
                    f"然后 sudo systemctl daemon-reload && sudo systemctl restart {unit or '<unit>'}。",
                )
            return (
                "systemd",
                f"检测到 systemd 托管 (unit={unit or 'unknown'}, Restart={policy or 'unknown'})。"
                "进程将以非零退出码退出以触发 systemd 自动拉起。",
            )
        if os.path.exists("/.dockerenv") or os.environ.get("KUBERNETES_SERVICE_HOST"):
            return ("docker", "运行在容器中,需启用 --restart=unless-stopped / K8s 重启策略才会自动拉起")
        if os.environ.get("SUPERVISOR_ENABLED") or os.environ.get("SUPERVISOR_PROCESS_NAME"):
            return ("supervisord", "检测到 supervisord 托管,autorestart=true 时退出后会被拉起")
        if os.environ.get("PM2_HOME") or os.environ.get("pm_id"):
            return ("pm2", "检测到 PM2 托管,退出后将自动拉起")
        # 宝塔面板通常用 supervisor / systemd,极少数情况下用自己的守护
        try:
            import psutil  # type: ignore
            p = psutil.Process().parent()
            while p is not None:
                name = (p.name() or "").lower()
                if "supervisord" in name:
                    return ("supervisord", "父进程链含 supervisord,退出后将自动拉起")
                if "pm2" in name:
                    return ("pm2", "父进程链含 pm2,退出后将自动拉起")
                if "bt-panel" in name or "btpanel" in name:
                    return ("bt-panel", "检测到宝塔面板进程,退出后由面板守护重启")
                p = p.parent()
        except Exception:
            pass
        return ("none", "未检测到外部 supervisor,将使用 helper 脚本自托管重启")

    # ===== Windows =====
    if os.environ.get("CLASSROOM_WINDOWS_SUPERVISED") == "1":
        return ("windows-managed", "由课堂服务端启动管理器托管重启")
    try:
        import psutil  # type: ignore
        p = psutil.Process().parent()
        chain = []
        while p is not None and len(chain) < 8:
            try:
                chain.append((p.name() or "").lower())
            except Exception:
                break
            try:
                p = p.parent()
            except Exception:
                break
        if any("nssm" in n for n in chain):
            return ("nssm", "检测到 NSSM 服务托管,退出后将由 NSSM 自动拉起")
        # Windows 服务 (任何走 SCM 启动的进程,父链含 services.exe)
        if any("services.exe" == n for n in chain):
            return ("scm", "检测到 Windows 服务管理器托管,退出后将自动拉起")
        # 任务计划 (schtasks):父进程是 taskeng.exe / svchost.exe + 没有控制台
        if any(n in ("taskeng.exe", "wmiprvse.exe") for n in chain):
            return ("schtasks", "检测到任务计划程序启动,但任务计划不会在进程退出后自动重启,将使用 helper")
    except Exception:
        pass
    return ("none", "未检测到外部 supervisor (cmd/bat/手动启动),将使用 helper 脚本自托管重启")


def resolve_supervisor(cfg_override: str = "") -> Tuple[SupervisorKind, str, bool]:
    """综合配置 override 和自动探测,返回 (kind, hint, overridden)。"""
    override = (cfg_override or "").strip().lower()
    if override and override != "auto":
        return (override, f"配置文件强制 supervised_by={override}", True)
    kind, hint = detect_supervisor()
    return (kind, hint, False)


# ---------------------------------------------------------------------------
#  Restart state 持久化
# ---------------------------------------------------------------------------


def _restart_state_path(data_dir: Path) -> Path:
    return data_dir / "restart_state.json"


def build_relaunch_argv(orig_argv, executable, argv) -> list:
    """构造 helper 重启时复用的完整命令行(含解释器)。

    优先用 sys.orig_argv(Python 3.10+):它保留了 `-m server.app` 这种模块启动形式,
    以及解释器自身的 flag(-X utf8 / -O ...)。

    为什么不能只用 [sys.executable] + sys.argv:
      `python -m server.app` 启动后 sys.argv 会塌缩成 ['/path/server/app.py'](-m 丢了),
      于是 [executable] + argv = `python /path/server/app.py`,helper 拉起时被当成
      **脚本**跑;而 server/app.py 用的是相对导入(from .config ...),脚本模式下
      直接 ImportError: attempted relative import with no known parent package,新进程
      秒崩 → 端口永远起不来。宝塔(btpanel)部署下 helper "拉不起新进程"就是这个根因。

    orig_argv 不可用(老解释器 / 嵌入)时回退到旧行为 [executable] + argv。
    返回全新的 str 列表,不泄露 sys.orig_argv 引用。
    """
    orig = [str(a) for a in (orig_argv or []) if a is not None]
    if orig:
        return orig
    return [str(executable)] + [str(a) for a in (argv or [])]


def write_restart_state(data_dir: Path, host: str, port: int) -> None:
    """保存当前进程的启动参数,helper 重启时复用。

    在 lifespan 启动早期调用一次即可。argv/cwd 选定后不会随运行时变化。
    """
    # 选择性透传 PYTHONUNBUFFERED / PYTHONPATH 等启动相关 env,避免把整个 env dump 落盘
    env_keys = (
        "PYTHONUNBUFFERED", "PYTHONPATH", "PYTHONIOENCODING",
        "PROGRAMDATA",  # Windows 数据目录常依赖此变量
    )
    env_overrides = {k: os.environ[k] for k in env_keys if k in os.environ}

    state = {
        # 用 sys.orig_argv 复原原始启动方式(保留 `-m server.app`),避免 helper 把
        # 模块启动误当脚本跑导致相对导入崩溃。见 build_relaunch_argv 注释。
        "argv": build_relaunch_argv(getattr(sys, "orig_argv", None), sys.executable, sys.argv),
        "cwd": os.getcwd(),
        "env_overrides": env_overrides,
        "expected_host": host,
        "expected_port": port,
        "saved_at": int(time.time()),
        "saved_by_pid": os.getpid(),
    }
    path = _restart_state_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        logger.info("restart_state saved: argv=%s cwd=%s port=%s", state["argv"], state["cwd"], port)
    except Exception as exc:
        logger.warning("failed to save restart_state: %s", exc)
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


# ---------------------------------------------------------------------------
#  instance_id (供前端确认"真的换了新进程")
# ---------------------------------------------------------------------------


def make_instance_id() -> str:
    return f"{int(time.time())}-{secrets.token_hex(4)}"


# ---------------------------------------------------------------------------
#  执行重启
# ---------------------------------------------------------------------------


def _spawn_helper(data_dir: Path) -> Optional[int]:
    """启动独立的 restart helper 进程,返回 helper pid。失败返回 None。"""
    import subprocess

    # helper 脚本路径:tools/server_restart_helper.py (相对项目根)
    helper_path = Path(__file__).resolve().parent.parent / "tools" / "server_restart_helper.py"
    if not helper_path.is_file():
        logger.error("restart helper not found: %s", helper_path)
        return None

    state_path = _restart_state_path(data_dir)
    if not state_path.is_file():
        logger.error("restart_state.json not found: %s", state_path)
        return None

    args = [sys.executable, str(helper_path), str(os.getpid()), str(state_path)]
    logger.info("spawning restart helper: %s", args)

    kwargs: dict = {
        "close_fds": True,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "cwd": str(Path(__file__).resolve().parent.parent),
    }
    if os.name == "nt":
        # DETACHED_PROCESS (0x8) | CREATE_NEW_PROCESS_GROUP (0x200)
        # 让 helper 脱离当前 console,父进程的 cmd 窗口关掉也不影响
        kwargs["creationflags"] = 0x00000008 | 0x00000200
    else:
        kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(args, **kwargs)
        return proc.pid
    except Exception as exc:
        logger.error("failed to spawn restart helper: %s", exc)
        return None


async def perform_restart(app, supervised_by: str, broadcast_will_restart: bool = True) -> None:
    """执行重启流程。已在异步任务中调用,不会阻塞 HTTP 响应。

    流程:
      1. (可选) 广播 system.will_restart 给在线学生客户端,触发它们的重连逻辑
      2. 短暂 sleep,让 HTTP 200 响应送达浏览器
      3. 如果是自托管 (none / schtasks) 路径,先 spawn helper
      4. os._exit(0) 干净退出 (避免 uvicorn 优雅关停里某些后台任务卡住影响重启)
    """
    import asyncio

    kind, hint, _overridden = resolve_supervisor(supervised_by)
    logger.info("perform_restart: supervised_by=%s (%s)", kind, hint)

    # ---- 1) 广播 will_restart ----
    if broadcast_will_restart:
        try:
            from .websocket import device_hub
            online_ids = list(device_hub.get_online_devices())
            if online_ids:
                msg = {
                    "type": "system",
                    "module": "system",
                    "action": "will_restart",
                    "data": {
                        "reason": "admin_restart",
                        "eta_sec": 12,
                    },
                }
                # 并发广播,逐个失败不影响其他
                async def _send(did: str) -> None:
                    try:
                        await device_hub.send_to_device(did, msg)
                    except Exception:
                        pass
                await asyncio.gather(*[_send(d) for d in online_ids], return_exceptions=True)
                logger.info("broadcast will_restart to %d clients", len(online_ids))
        except Exception:
            logger.warning("broadcast will_restart failed", exc_info=True)

    # ---- 2) 让 HTTP 200 先返回 ----
    await asyncio.sleep(1.5)

    # ---- 3) 关闭 ws + 释放资源 ----
    try:
        from .websocket import device_hub
        for did, conn in list(device_hub.get_all_connections().items()):
            try:
                await conn.websocket.close(code=4015, reason="Server restarting")
            except Exception:
                pass
    except Exception:
        pass

    # ---- 4) 自托管 → spawn helper ----
    # 用 will_supervisor_relaunch 而不是 is_auto_relaunching:systemd 但 Restart=no
    # (如宝塔 btpanel.service 误判场景)不会真的拉起我们,回退到 helper 自托管。
    if not will_supervisor_relaunch(kind):
        from .config import get_data_dir
        helper_pid = _spawn_helper(get_data_dir())
        if helper_pid is None:
            logger.error("restart helper failed to spawn; refusing to exit")
            return
        logger.info("restart helper spawned: pid=%s", helper_pid)
        # 给 helper 一点时间 attach 到我们的 pid
        await asyncio.sleep(0.5)
    else:
        logger.info("supervisor=%s will relaunch us; exiting cleanly", kind)

    # ---- 5) 干净退出 ----
    # 用 os._exit 而不是 sys.exit,避免 uvicorn 优雅关停里某些后台任务无限等待。
    #
    # 退出码用 42 (非零) 而不是 0 的原因:
    #   - systemd Restart=on-failure 只在非零退出 / 信号 / coredump 时拉起,exit(0) 不算
    #     "失败" → 不重启。社区最常用的 unit 配置就是 on-failure,如果用 exit(0) 会失效。
    #   - nssm 默认 "Restart application on exit" 任何退出码都拉,不影响。
    #   - docker --restart=on-failure 同样需要非零,--restart=always 则两者都可。
    #   - supervisord autorestart=true 默认会处理非零退出。
    # 自托管 (none) 路径下我们已经 spawn 了 helper,exit code 不重要,统一用 42 即可。
    logger.info("exiting process for restart (code=42 to trigger Restart=on-failure)")
    # flush 日志
    try:
        for h in logging.getLogger().handlers:
            try:
                h.flush()
            except Exception:
                pass
    except Exception:
        pass
    os._exit(42)


# ---------------------------------------------------------------------------
#  端口探测 (供前端/helper 用,但主要在 helper 里调)
# ---------------------------------------------------------------------------


def is_port_listening(host: str, port: int, timeout: float = 1.0) -> bool:
    """探测 host:port 是否有进程在监听 (TCP)。"""
    try:
        with socket.create_connection((host or "127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False
