"""Bounded, shell-free LAN rule reconciliation for firewalld and UFW."""
import ipaddress
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import time
from contextvars import ContextVar
from pathlib import Path

_deadline = ContextVar('firewall_deadline', default=None)


def is_admin():
    return getattr(os, 'geteuid', lambda: -1)() == 0


def private_networks():
    import psutil
    networks = set()
    stats = psutil.net_if_stats()
    for name, addresses in psutil.net_if_addrs().items():
        if name not in stats or not stats[name].isup:
            continue
        for address in addresses:
            if address.family != socket.AF_INET or not address.netmask:
                continue
            network = ipaddress.ip_network(f'{address.address}/{address.netmask}', strict=False)
            if network.is_private and not network.is_loopback and not network.is_link_local:
                networks.add(str(network))
    return sorted(networks)


def _run(args):
    remaining = (_deadline.get() or (time.monotonic() + 30)) - time.monotonic()
    if remaining <= 0:
        raise TimeoutError('防火墙操作超过 30 秒，请重试')
    return subprocess.run(args, capture_output=True, text=True, encoding='utf-8',
                          errors='replace', timeout=min(8, remaining), env={**os.environ, 'LC_ALL': 'C'},
                          stdin=subprocess.DEVNULL)


def _checked(args):
    result = _run(args)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or f'exit {result.returncode}').strip()[:500])
    return result.stdout.strip()


def _rich(entry):
    return (f'rule family="ipv4" source address="{entry["network"]}" '
            f'port port="{entry["port"]}" protocol="{entry["protocol"]}" accept')


def _ufw(entry):
    return ['allow', 'from', entry['network'], 'to', 'any', 'port', str(entry['port']), 'proto', entry['protocol']]


def _args(entry, action):
    if entry['backend'] == 'ufw':
        return ['ufw', *(['delete'] if action == 'remove' else []), *_ufw(entry)]
    return ['firewall-cmd', *(['--permanent'] if entry['permanent'] else []),
            '--zone=' + entry['zone'], f'--{action}-rich-rule=' + _rich(entry)]


def _validate(entry):
    """Persisted ownership never supplies arbitrary command arguments."""
    if entry.get('backend') not in ('ufw', 'firewalld') or entry.get('protocol') not in ('tcp', 'udp'):
        raise ValueError('防火墙规则记录格式不正确')
    if type(entry.get('port')) is not int or not 1 <= entry['port'] <= 65535:
        raise ValueError('防火墙端口记录不正确')
    net = ipaddress.IPv4Network(entry['network'])
    if not net.is_private or net.is_loopback or net.is_link_local:
        raise ValueError('防火墙来源范围记录不正确')
    if entry['backend'] == 'firewalld':
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}', entry.get('zone', '')) or type(entry.get('permanent')) is not bool:
            raise ValueError('防火墙区域记录不正确')
    return entry


def _save(path, entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(entries, ensure_ascii=False), encoding='utf-8')
    os.replace(temp, path)


def _ufw_entries(text):
    entries = set()
    for line in text.splitlines():
        try:
            tokens = shlex.split(line)
            if tokens[:2] != ['ufw', 'allow'] or any(t in tokens for t in ('out', 'on', 'app', 'log', 'log-all')):
                continue
            if tokens[tokens.index('to') + 1] != 'any':
                continue
            network = str(ipaddress.IPv4Network(tokens[tokens.index('from') + 1], strict=False))
            port = int(tokens[tokens.index('port') + 1])
            protocol = tokens[tokens.index('proto') + 1]
            entries.add((network, port, protocol))
        except (ValueError, IndexError):
            continue
    return entries


def manage(tcp, udp, state_path: Path, repair: bool):
    token = _deadline.set(time.monotonic() + 30)
    try:
        return _manage(tcp, udp, state_path, repair)
    finally:
        _deadline.reset(token)


def _manage(tcp, udp, state_path: Path, repair: bool):
    admin = is_admin()
    base = dict(backend='linux', can_repair=admin, networks=[])
    if not admin:
        return dict(base, status='permission_required', message='需要 root 权限检测或添加 Linux 防火墙规则；不会自动提权。')
    active, installed = [], []
    if shutil.which('firewall-cmd'):
        installed.append('firewalld')
        state = _run(['firewall-cmd', '--state'])
        if state.returncode == 0 and state.stdout.strip() == 'running':
            active.append('firewalld')
        elif state.returncode not in (0, 252):
            raise RuntimeError(state.stderr or state.stdout)
    if shutil.which('ufw'):
        installed.append('ufw')
        status = _checked(['ufw', 'status'])
        if 'Status: active' in status:
            active.append('ufw')
        elif 'Status: inactive' not in status:
            raise RuntimeError('无法判断 UFW 状态')
    if len(active) > 1:
        return dict(base, status='unsupported', can_repair=False, message='同时启用了 firewalld 和 UFW，请管理员统一防火墙管理方式。')
    if not active:
        return dict(base, status='inactive' if installed else 'unsupported', can_repair=False,
                    message='未发现运行中的 firewalld/UFW；未修改系统。其他防火墙或网络策略仍需另行检查。')
    backend = active[0]
    networks = private_networks()
    base.update(backend=backend, networks=networks)
    if not networks or len(networks) > 8:
        return dict(base, status='unsupported', can_repair=False, message='未找到可用的局域网 IPv4 子网，或子网过多，请手动配置规则。')
    zones = ['']
    inventory = {}
    if backend == 'firewalld':
        output = _checked(['firewall-cmd', '--get-active-zones'])
        zones = [line.split()[0] for line in output.splitlines() if line and not line[0].isspace()]
        if not zones:
            zones = [_checked(['firewall-cmd', '--get-default-zone'])]
        if len(zones) > 8 or any(not re.fullmatch(r'[A-Za-z0-9_-]{1,32}', z) for z in zones):
            raise ValueError('防火墙区域过多或名称无效，请手动配置')
        for zone in zones:
            for permanent in (False, True):
                text = _checked(['firewall-cmd', *(['--permanent'] if permanent else []), '--zone=' + zone, '--list-rich-rules'])
                inventory[zone, permanent] = {tuple(shlex.split(line)) for line in text.splitlines() if line}
    else:
        inventory = _ufw_entries(_checked(['ufw', 'show', 'added']))
    desired = []
    for network in networks:
        for protocol, port in [('tcp', tcp), *[('udp', p) for p in sorted({8079, udp})]]:
            for zone in zones:
                for permanent in ((False, True) if backend == 'firewalld' else (False,)):
                    desired.append(_validate(dict(backend=backend, network=network, protocol=protocol,
                                                  port=port, zone=zone, permanent=permanent)))
    def exists(entry):
        if backend == 'ufw':
            return (entry['network'], entry['port'], entry['protocol']) in inventory
        return tuple(shlex.split(_rich(entry))) in inventory[entry['zone'], entry['permanent']]
    missing = [entry for entry in desired if not exists(entry)]
    if not repair:
        return dict(base, status='missing' if missing else 'configured',
                    message=f'当前端口尚缺少 {len(missing)} 项局域网规则。' if missing else '当前端口的局域网规则已配置；尚未验证跨机器连通性。')
    owned = json.loads(state_path.read_text(encoding='utf-8')) if state_path.exists() else []
    if not isinstance(owned, list) or len(owned) > 1024:
        raise ValueError('防火墙规则记录损坏，请管理员检查')
    owned = [_validate(entry) for entry in owned]
    # Persist ownership after each successful addition. Do not adopt existing rules.
    for entry in missing:
        output = _checked(_args(entry, 'add'))
        if backend == 'ufw' and 'Skipping adding existing rule' in output:
            continue  # Never claim an administrator's existing rule as ours.
        if entry not in owned:
            owned.append(entry)
            try:
                _save(state_path, owned)
            except Exception:
                _checked(_args(entry, 'remove'))
                raise
    verified = _manage(tcp, udp, state_path, False)
    if verified['status'] != 'configured':
        return verified
    # New rules are all in place before removing obsolete rules we created.
    for entry in list(owned):
        if entry['backend'] == backend and entry not in desired:
            _checked(_args(entry, 'remove'))
            owned.remove(entry)
            _save(state_path, owned)
    return dict(base, status='configured', message='当前端口的局域网规则已配置；尚未验证跨机器连通性。')
