"""Password verifiers live outside the ZIP update tree, readable only by admins."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import stat

_LINK_TAGS = {
    getattr(stat, 'IO_REPARSE_TAG_SYMLINK', 0xA000000C),
    getattr(stat, 'IO_REPARSE_TAG_MOUNT_POINT', 0xA0000003),
}
_SECURITY_CACHE: dict | None = None


def _is_link(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or getattr(st, 'st_reparse_tag', 0) in _LINK_TAGS


def state_dir():
    return Path(os.environ.get('PROGRAMDATA', r'C:\ProgramData')) / 'ClassroomControl' / 'client-installer'


def make_verifier(password):
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError('Uninstall password must contain at least 8 characters')
    salt = secrets.token_bytes(32)
    return {'algorithm': 'pbkdf2-sha256', 'iterations': 600000, 'salt': salt.hex(),
            'digest': hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, 600000).hex()}


def check_password(verifier, password):
    try:
        if verifier['algorithm'] != 'pbkdf2-sha256' or not 600000 <= verifier['iterations'] <= 2000000:
            return False
        digest = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), bytes.fromhex(verifier['salt']), verifier['iterations'])
        return hmac.compare_digest(digest.hex(), verifier['digest'])
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def _win_security_context() -> dict:
    global _SECURITY_CACHE
    if _SECURITY_CACHE is not None and _SECURITY_CACHE.get('pid') == os.getpid():
        return _SECURITY_CACHE
    import ntsecuritycon
    import win32api
    import win32con
    import win32security
    token = win32security.OpenProcessToken(
        win32api.GetCurrentProcess(),
        win32con.TOKEN_ADJUST_PRIVILEGES | win32con.TOKEN_QUERY,
    )
    try:
        for name in ('SeRestorePrivilege', 'SeTakeOwnershipPrivilege'):
            luid = win32security.LookupPrivilegeValue(None, name)
            win32security.AdjustTokenPrivileges(token, False, [(luid, win32con.SE_PRIVILEGE_ENABLED)])
    finally:
        token.Close()
    admins = win32security.ConvertStringSidToSid('S-1-5-32-544')
    system = win32security.ConvertStringSidToSid('S-1-5-18')
    users = win32security.ConvertStringSidToSid('S-1-5-32-545')
    inherit_flags = win32con.OBJECT_INHERIT_ACE | win32con.CONTAINER_INHERIT_ACE

    def _build_acl(flags: int, include_users: bool):
        acl = win32security.ACL()
        for sid in (admins, system):
            acl.AddAccessAllowedAceEx(win32security.ACL_REVISION, flags, ntsecuritycon.FILE_ALL_ACCESS, sid)
        if include_users:
            acl.AddAccessAllowedAceEx(
                win32security.ACL_REVISION, flags,
                ntsecuritycon.FILE_GENERIC_READ | ntsecuritycon.FILE_GENERIC_EXECUTE, users,
            )
        return acl

    _SECURITY_CACHE = {
        'pid': os.getpid(),
        'admins': admins,
        'acl': {
            (True, False): _build_acl(inherit_flags, False),
            (False, False): _build_acl(0, False),
            (True, True): _build_acl(inherit_flags, True),
            (False, True): _build_acl(0, True),
        },
    }
    return _SECURITY_CACHE


def protect_directory(path, users_read=False):
    path = Path(path)
    if _is_link(path):
        raise ValueError('Cannot protect linked state path')
    if not path.exists():
        path.mkdir(parents=True, exist_ok=True)
    if os.name == 'nt':
        import win32security
        ctx = _win_security_context()
        acl = ctx['acl'][(path.is_dir(), bool(users_read))]
        win32security.SetNamedSecurityInfo(
            str(path), win32security.SE_FILE_OBJECT,
            win32security.DACL_SECURITY_INFORMATION
            | win32security.PROTECTED_DACL_SECURITY_INFORMATION
            | win32security.OWNER_SECURITY_INFORMATION,
            ctx['admins'], None, acl, None,
        )
    else:
        path.chmod(0o700)


def protect_tree(root_path, users_read=False, fresh_top_dirs=()):
    """Apply a protected inheritable DACL on root_path in a single pass.

    Setting PROTECTED_DACL with (OI)(CI) on root_path propagates permissions to
    all non-protected descendants natively. Only pre-existing children that carry
    a legacy SE_DACL_PROTECTED bit need to be switched back to UNPROTECTED_DACL.
    """
    root_path = Path(root_path)
    if _is_link(root_path):
        raise ValueError('Cannot protect linked state path')
    if not root_path.exists():
        root_path.mkdir(parents=True, exist_ok=True)
    # Reject symlinks/junctions anywhere inside the tree before changing ACLs.
    candidates: list[tuple[Path, bool]] = []
    fresh_names = {name.lower() for name in fresh_top_dirs}
    for current, dirnames, filenames in os.walk(root_path, followlinks=False):
        base = Path(current)
        is_root = base == root_path
        for dname in list(dirnames):
            child_dir = base / dname
            if _is_link(child_dir):
                raise ValueError('Cannot protect linked state path')
            if not (is_root and dname.lower() in fresh_names):
                candidates.append((child_dir, True))
            else:
                # Still verify no links exist inside freshly copied directory trees,
                # without queueing thousands of freshly-inheriting files for ACL queries.
                for sub_cur, sub_dirs, sub_files in os.walk(child_dir, followlinks=False):
                    sub_base = Path(sub_cur)
                    for item in (*sub_dirs, *sub_files):
                        if _is_link(sub_base / item):
                            raise ValueError('Cannot protect linked state path')
                dirnames.remove(dname)
        for fname in filenames:
            child_file = base / fname
            if _is_link(child_file):
                raise ValueError('Cannot protect linked state path')
            candidates.append((child_file, False))

    protect_directory(root_path, users_read=users_read)
    if os.name != 'nt':
        return
    import win32security
    ctx = _win_security_context()
    for target, is_dir in candidates:
        sd = win32security.GetFileSecurity(str(target), win32security.DACL_SECURITY_INFORMATION)
        if sd.GetSecurityDescriptorControl()[0] & win32security.SE_DACL_PROTECTED:
            win32security.SetNamedSecurityInfo(
                str(target), win32security.SE_FILE_OBJECT,
                win32security.DACL_SECURITY_INFORMATION
                | win32security.UNPROTECTED_DACL_SECURITY_INFORMATION
                | win32security.OWNER_SECURITY_INFORMATION,
                ctx['admins'], None, ctx['acl'][(is_dir, bool(users_read))], None,
            )


def read_secret_file(path):
    path = Path(path)
    if _is_link(path):
        raise PermissionError('Secret file must not be a link')
    if os.name == 'nt':
        import win32security
        sd = win32security.GetFileSecurity(str(path), win32security.DACL_SECURITY_INFORMATION)
        acl = sd.GetSecurityDescriptorDacl()
        if acl is None:
            raise PermissionError('Secret file has no protected access control')
        allowed = {'S-1-5-18', 'S-1-5-32-544'}
        for index in range(acl.GetAceCount()):
            ace = acl.GetAce(index)
            if ace[0][0] == 0 and win32security.ConvertSidToStringSid(ace[2]) not in allowed:
                raise PermissionError('Secret file must grant access only to Administrators and SYSTEM')
    return json.loads(path.read_text(encoding='utf-8-sig'))


def read_state(root, directory=None):
    path = (directory or state_dir()) / 'installation.json'
    if not path.exists(): return {}
    state = json.loads(path.read_text(encoding='utf-8'))
    if Path(state.get('root', '')).resolve() != root.resolve():
        raise ValueError('Another client installation owns the protected installer state')
    return state


def authorize(root, password, directory=None):
    state = read_state(root, directory)
    if not state or not check_password(state.get('verifier', {}), password):
        raise PermissionError('Incorrect uninstall password or missing protected installation record')
    return state


def require_legacy_authorization(root):
    # Legacy ZIP installs without installer state retain their existing behavior.
    if (state_dir() / 'installation.json').exists():
        import getpass
        authorize(root, getpass.getpass('Uninstall password: '))
