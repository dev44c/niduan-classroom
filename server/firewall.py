"""Local firewall diagnostics; synchronous OS work runs via asyncio.to_thread."""
import logging
import sys
import threading

from .config import BASE_DIR, get_data_dir

logger = logging.getLogger(__name__)
_lock = threading.Lock()


def _windows(tcp, udp, repair):
    import ctypes
    import pythoncom
    import win32com.client
    from tools.server_windows.firewall import configure_firewall, inspect_firewall
    admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    base = dict(backend='windows', can_repair=admin, networks=['LocalSubnet'])
    pythoncom.CoInitialize()
    try:
        policy = win32com.client.Dispatch('HNetCfg.FwPolicy2')
        active = policy.CurrentProfileTypes
        enabled = any(policy.FirewallEnabled(p) for p in (1, 2, 4) if active & p)
        del policy  # Release COM objects before uninitializing this worker thread.
        if not enabled:
            return dict(base, status='inactive', can_repair=False, message='当前 Windows 防火墙未启用；未修改系统，其他安全软件仍需检查。')
        if inspect_firewall(BASE_DIR, tcp, udp):
            return dict(base, status='configured', message='当前端口的局域网规则已配置；尚未验证跨机器连通性。')
        if repair and not admin:
            return dict(base, status='permission_required', message='服务端需要管理员或 SYSTEM 权限才能添加规则；不会在网页请求中弹出提权窗口。')
        if repair:
            with configure_firewall(BASE_DIR, tcp_port=tcp, udp_port=udp):
                if not inspect_firewall(BASE_DIR, tcp, udp):
                    raise RuntimeError('规则写入后校验失败')
            return dict(base, status='configured', message='当前端口的局域网规则已配置；尚未验证跨机器连通性。')
        return dict(base, status='missing', message='当前端口缺少本程序管理的局域网放行规则。')
    finally:
        pythoncom.CoUninitialize()


def manage_firewall(config, repair=False):
    ports = dict(tcp_port=int(config.server.port), udp_port=int(config.deployment.discovery_port))
    udp_ports = sorted({8079, ports["udp_port"]})
    base = dict(udp_ports=udp_ports, backend=sys.platform, can_repair=False, networks=[], **ports)
    if not _lock.acquire(blocking=False):
        return dict(base, status='busy', message='另一个防火墙检测或更新正在运行，请稍后重试。')
    try:
        if not all(1 <= p <= 65535 for p in ports.values()):
            raise ValueError('端口必须在 1–65535 之间')
        if sys.platform == 'win32':
            result = _windows(ports['tcp_port'], ports['udp_port'], repair)
        elif sys.platform.startswith('linux'):
            from .firewall_linux import manage
            result = manage(ports['tcp_port'], ports['udp_port'], get_data_dir() / 'firewall-managed.json', repair)
        else:
            result = dict(base, status='unsupported', message='当前系统不支持自动配置防火墙，请手动放行所示端口。')
        return dict(result, udp_ports=udp_ports, **ports)
    except Exception as exc:
        logger.warning('firewall %s failed: %s', 'repair' if repair else 'inspect', exc)
        return dict(base, status='error', message=f'防火墙检测或更新未完成：{str(exc)[:400]}。请检查服务权限及系统策略后重试。')
    finally:
        _lock.release()
