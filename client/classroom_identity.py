"""Ephemeral, connection-bound classroom authority and guarded lock receipts."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import threading

CAPABILITY = 'classroom.guarded_lock.v1'
IDENTITY_FIELDS = ('server_instance_id', 'session_id', 'student_id', 'binding_revision', 'expires_at_utc')
TEXT_OPTIONS = {'message': 4096, 'title': 200, 'bg_color': 32, 'text_color': 32}
BOOL_OPTIONS = {'lock_input', 'lock_keyboard', 'lock_mouse', 'lock_sound'}


def utc(value):
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError('invalid timestamp')
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        raise ValueError('timezone required')
    return dt.astimezone(timezone.utc)


def expected_identity(value):
    if not isinstance(value, dict) or set(value) != set(IDENTITY_FIELDS):
        raise ValueError('invalid expected identity')
    result = dict(value)
    for key in ('server_instance_id', 'student_id'):
        if not isinstance(value[key], str) or not value[key].strip() or len(value[key]) > 200:
            raise ValueError('invalid identity string')
    for key in ('session_id', 'binding_revision'):
        if type(value[key]) is not int or value[key] <= 0:
            raise ValueError('invalid identity revision')
    result['expires_at_utc'] = utc(value['expires_at_utc']).isoformat()
    return result


def guarded_request(value):
    if not isinstance(value, dict) or set(value) != {'action_id', 'expected', 'expires_at', 'options'}:
        raise ValueError('invalid guarded request')
    aid = value['action_id']
    if not isinstance(aid, str) or not aid.strip() or len(aid) > 200:
        raise ValueError('invalid action id')
    expected = expected_identity(value['expected'])
    deadline = utc(value['expires_at'])
    if deadline > utc(expected['expires_at_utc']):
        raise ValueError('action outlives classroom')
    options = value['options']
    if not isinstance(options, dict) or set(options) - TEXT_OPTIONS.keys() - BOOL_OPTIONS:
        raise ValueError('invalid options')
    for key, option in options.items():
        if key in TEXT_OPTIONS and (not isinstance(option, str) or len(option) > TEXT_OPTIONS[key]):
            raise ValueError('invalid text option')
        if key in BOOL_OPTIONS and type(option) is not bool:
            raise ValueError('invalid boolean option')
    return dict(action_id=aid, expected=expected, expires_at=deadline.isoformat(), options=dict(options))


class ClassroomIdentityStore:
    def __init__(self, *, current=lambda binding: False, same=lambda a, b: a is b, clock=None):
        self.lock = threading.RLock()
        self.current = current
        self.same = same
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._identities = {}

    def apply(self, origin: str, identity: dict, *, allow_unbound_transition: bool = False) -> bool:
        binding = identity.get('__binding__')
        if origin not in ('local', 'remote') or not self.current(binding):
            return False
        try:
            valid = identity.get('identity_valid') is True
            instance, sid, rev = (identity[k] for k in ('server_instance_id','session_id','binding_revision'))
            if not isinstance(instance, str) or not instance or len(instance)>200 or type(sid) is not int or sid<=0 or type(rev) is not int or rev<0:
                return False
            value = expected_identity({k:identity[k] for k in IDENTITY_FIELDS}) if valid else dict(server_instance_id=instance, session_id=sid, binding_revision=rev)
            if valid and utc(value['expires_at_utc']) <= self.clock():
                return False
        except (KeyError, ValueError, TypeError, OverflowError):
            return False
        with self.lock:
            # Validation outside the mutation lock may have waited behind a
            # replacement synchronization; never overwrite it with old authority.
            if not self.current(binding) or (valid and utc(value['expires_at_utc']) <= self.clock()):
                return False
            previous = self._identities.get(origin)
            if previous and previous['value']['server_instance_id'] != instance and self.same(previous['binding'], binding):
                return False
            if previous and previous['value']['server_instance_id'] == instance:
                old = previous['value']
                transition = allow_unbound_transition and not valid and old['session_id'] != sid
                if not valid and old['session_id'] != sid and not transition:
                    return False
                if rev < old['binding_revision']:
                    return False
                # A new unsigned classroom is context only, not binding
                # authority. Starting one need not advance device highwater.
                if not transition and rev == old['binding_revision'] and (value != old or valid != previous['valid']):
                    return False
            self._identities[origin] = {'value':value, 'binding':binding, 'valid':valid}
            return True

    def clear(self, origin, server_instance_id, session_id, binding_revision):
        with self.lock:
            old = self._identities.get(origin)
            if not old:
                return
            value = old['value']
            if (value['server_instance_id'],value['session_id']) != (server_instance_id, session_id) or binding_revision < value['binding_revision'] or (binding_revision == value['binding_revision'] and old['valid']):
                return
            old['value'] = dict(server_instance_id=server_instance_id,session_id=session_id,binding_revision=binding_revision)
            old['valid'] = False

    def matches(self, origin, expected, binding=None):
        try:
            value = expected_identity(expected)
        except (ValueError,TypeError,KeyError):
            return False
        with self.lock:
            old = self._identities.get(origin)
            return bool(old and old['valid'] and old['value']==value and self.current(old['binding'])
                        and (binding is None or (self.current(binding) and self.same(old['binding'],binding)))
                        and utc(value['expires_at_utc']) > self.clock())

    def instance(self, origin):
        with self.lock:
            old = self._identities.get(origin)
            return old['value']['server_instance_id'] if old and self.current(old['binding']) else ''


class GuardedActions:
    """All effects execute from a controller GUI ticket, never on admission."""
    def __init__(self, store, controller, feature_lock, *, allowed, effects, capacity=256, ttl=600):
        self.store, self.controller, self.feature_lock = store, controller, feature_lock
        self.allowed, self.effects = allowed, effects
        self.capacity, self.ttl = capacity, ttl
        self.entries = {}

    def _finish(self, entry, status, error=''):
        entry['result'] = dict(action_id=entry['request']['action_id'], status=status,
                               applied=None if status=='unknown' else status=='confirmed', error_code=error)
        entry['finished'] = self.store.clock().timestamp()
        return {'ok':status in ('pending','confirmed'), **entry['result']}

    def _prune(self):
        now = self.store.clock().timestamp()
        for key, entry in list(self.entries.items()):
            deadline = utc(entry['request']['expires_at']).timestamp()
            if entry['result']['status']=='pending' and now>=deadline:
                self._finish(entry,'skipped','expired')
            if entry.get('finished') is not None and now>=max(deadline,entry['finished']+self.ttl):
                del self.entries[key]

    def submit(self, origin, binding, payload):
        try:
            request = guarded_request(payload)
        except (ValueError,TypeError,KeyError,OverflowError):
            return {'ok':False,'status':'skipped','applied':False,'error_code':'invalid_guard'}
        with self.store.lock:
            self._prune()
            key = (origin,request['expected']['server_instance_id'],request['action_id'])
            fingerprint = json.dumps(request,sort_keys=True,separators=(',',':'))
            old = self.entries.get(key)
            if old:
                if old['fingerprint'] != fingerprint:
                    return {'ok':False,'status':'skipped','applied':False,'error_code':'action_id_conflict'}
                return {'ok':old['result']['status'] in ('pending','confirmed'),**old['result']}
            if len(self.entries)>=self.capacity:
                return {'ok':False,'status':'skipped','applied':False,'error_code':'guard_capacity'}
            entry = dict(request=request,fingerprint=fingerprint,finished=None)
            self.entries[key] = entry
            self._finish(entry,'pending')
            entry['finished'] = None

            def guard():
                return (entry['result']['status']=='pending' and self.allowed()
                        and utc(request['expires_at'])>self.store.clock()
                        and self.store.matches(origin,request['expected'],binding))

            def cancel():
                with self.store.lock:
                    if entry['result']['status']=='pending': self._finish(entry,'skipped','cancelled')

            def apply(display):
                with self.store.lock:
                    if not guard():
                        if entry['result']['status']=='pending': self._finish(entry,'skipped','guard_changed')
                        return
                    def effects():
                        display()
                        self.effects(request['options'])
                    try:
                        applied = self.feature_lock.apply_guarded('classroom.lock_screen',origin,guard,effects)
                        self._finish(entry,'confirmed' if applied else 'skipped','' if applied else 'feature_locked')
                    except Exception:
                        self._finish(entry,'unknown','apply_failed')

            if not guard():
                return self._finish(entry,'skipped','guard_mismatch')
            queued = self.controller.queue_guarded(request['options'], apply, cancel)
            if not queued.get('ok'):
                return self._finish(entry,'failed','ui_unavailable')
            return {'ok':True,**entry['result']}

    def results(self, origin, instance=None):
        with self.store.lock:
            self._prune()
            return [dict(e['result'],server_instance_id=key[1]) for key,e in self.entries.items()
                    if key[0]==origin and (instance is None or key[1]==instance)]
