"""Installer-owned LAN rules, independent of the bundled Python path."""
import hashlib
import os
from contextlib import contextmanager
from pathlib import Path

from .paths import PRODUCT, config


def _names(root: Path) -> tuple[str, str]:
    identity = os.path.normcase(str(root.resolve())).encode('utf-8')
    prefix = f'{PRODUCT}-{hashlib.sha256(identity).hexdigest()[:16]}'
    return f'{prefix}-HTTP-LAN', f'{prefix}-Discovery-LAN'


def _port(value, label: str) -> int:
    if isinstance(value, bool) or not str(value).isdecimal() or not 1 <= int(value) <= 65535:
        raise ValueError(f'{label} 必须是 1–65535 的端口号')
    return int(value)


def _snapshot(rule) -> dict:
    # Copy values, not a live COM reference that Add may overwrite.
    fields = ('Name', 'Description', 'ApplicationName', 'ServiceName', 'Protocol',
              'LocalAddresses', 'RemoteAddresses', 'Direction', 'InterfaceTypes',
              'Enabled', 'Grouping', 'Profiles', 'EdgeTraversal', 'Action')
    state = {key: getattr(rule, key) for key in fields}
    if rule.Protocol in (6, 17):
        state.update(LocalPorts=rule.LocalPorts, RemotePorts=rule.RemotePorts)
    if rule.Interfaces:
        state['Interfaces'] = rule.Interfaces
    return state


def _make_rule(dispatch, values: dict):
    rule = dispatch('HNetCfg.FWRule')
    # Protocol must be set before port properties.
    for key, value in values.items():
        setattr(rule, key, value)
    return rule


@contextmanager
def configure_firewall(root: Path, *, tcp_port=None, udp_port=None):
    """Commit on success; restore only this installation's rules on failure."""
    import win32com.client
    cfg = config(root)
    tcp = _port(tcp_port if tcp_port is not None else (cfg.get('server') or {}).get('port', 8080), 'server.port')
    udp = _port(udp_port if udp_port is not None else (cfg.get('deployment') or {}).get('discovery_port', 8079), 'deployment.discovery_port')
    names = _names(root)
    dispatch = win32com.client.Dispatch
    try:
        rules = dispatch('HNetCfg.FwPolicy2').Rules
        before = [_snapshot(rule) for rule in rules if rule.Name in names]
    except Exception as exc:
        raise RuntimeError(f'无法读取 Windows 防火墙规则，请检查权限或安全策略：{exc}') from exc
    desired = []
    for name, protocol, port in zip(names, (6, 17), (str(tcp), ",".join(map(str, sorted({8079, udp}))))):
        desired.append(_make_rule(dispatch, dict(
            Name=name, Description=f'Classroom server LAN access: {root.resolve()}',
            Protocol=protocol, LocalPorts=str(port), RemoteAddresses='LocalSubnet',
            Direction=1, Profiles=2147483647, Action=1, Enabled=True,
            EdgeTraversal=False, Grouping=PRODUCT,
        )))
    try:
        for rule in desired:
            # Also clear stale application/path restrictions on owned rules.
            rules.Remove(rule.Name)
            rules.Add(rule)
        yield
    except BaseException as original:
        try:
            for name in names:
                rules.Remove(name)
            for state in before:
                rules.Add(_make_rule(dispatch, state))
        except Exception as recovery_error:
            raise RuntimeError(f'操作失败：{original}；防火墙规则恢复失败：{recovery_error}') from recovery_error
        raise


def remove_firewall(root: Path) -> None:
    """Leave manually created and other installations' rules alone."""
    import win32com.client
    rules = win32com.client.Dispatch('HNetCfg.FwPolicy2').Rules
    for name in _names(root):
        rules.Remove(name)


def inspect_firewall(root: Path, tcp: int, udp: int) -> bool:
    """Check our exact local rules; this is not an end-to-end connectivity test."""
    import win32com.client
    names = _names(root)
    existing = {r.Name: r for r in win32com.client.Dispatch('HNetCfg.FwPolicy2').Rules if r.Name in names}
    for name, protocol, port in zip(names, (6, 17), (str(tcp), ",".join(map(str, sorted({8079, udp}))))):
        r = existing.get(name)
        if r is None or not (
            r.Enabled and r.Direction == 1 and r.Action == 1 and r.Protocol == protocol
            and r.LocalPorts == str(port) and r.Profiles == 2147483647
            and r.RemoteAddresses.lower() == 'localsubnet'
            and r.LocalAddresses == '*' and r.RemotePorts == '*'
            and not r.ApplicationName and not r.ServiceName
            and not r.Interfaces and r.InterfaceTypes.lower() == 'all'
        ):
            return False
    return True
