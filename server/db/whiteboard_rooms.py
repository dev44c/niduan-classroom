"""Moderated temporary collaboration, ordered and deduplicated in SQLite."""
import hashlib
import json
import re
import secrets
import time
from datetime import datetime

from .models import get_db
from .whiteboard_crud import BoardError, save_board
from ..whiteboard import normalize_document, valid_id


def _hash(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _token(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', value):
        raise BoardError(404, 'room_unavailable')
    return _hash(value)


def _class_deadline(session):
    value = str(session['expires_at'] or '').strip()
    if not value:
        return None
    try:
        # Existing class sessions store server-local naive ISO dates; aware
        # timestamps also work. Never interpret a local timestamp as UTC.
        return datetime.fromisoformat(value).timestamp()
    except (ValueError, OverflowError, OSError):
        return 0  # Invalid expiry must not silently create an unlimited room.


def _class_status(conn, row):
    room = dict(row)
    if room['class_session_id'] is not None and not room['closed']:
        session = conn.execute('SELECT status,expires_at,created_at FROM class_sessions WHERE id=?', (room['class_session_id'],)).fetchone()
        deadline = _class_deadline(session) if session else None
        if deadline is not None:
            room['expires_at'] = min(room['expires_at'], int(deadline))
        if (session is None or session['status'] != 'active' or session['created_at'] != room['class_created_at']
                or (deadline is not None and deadline <= time.time())):
            room.update(closed=1, enabled=0, invite_hash='', close_reason='class_ended')
    if not room['closed'] and room['expires_at'] <= time.time():
        room.update(closed=1, enabled=0, close_reason='expired')
    return room


def list_class_choices(scope):
    with get_db() as conn:
        rows = conn.execute("SELECT id,title,class_name,created_by,expires_at,created_at FROM class_sessions WHERE status='active'" +
                            ('' if scope is None else ' AND created_by=?') + ' ORDER BY id DESC LIMIT 100',
                            () if scope is None else (scope,)).fetchall()
    now = time.time()
    return [{key: row[key] for key in ('id', 'title', 'class_name', 'created_by', 'expires_at')}
            for row in rows if (deadline := _class_deadline(row)) is None or deadline > now]


def _room(conn, room_id, scope=None, guest=False):
    row = conn.execute('SELECT * FROM whiteboard_rooms WHERE id=?', (room_id,)).fetchone()
    if row is None or (not guest and scope is not None and row['owner_name'] != scope):
        raise BoardError(404, 'room_unavailable')
    row = _class_status(conn, row)
    if guest:
        owner = conn.execute("SELECT 1 FROM users u WHERE u.id=? AND u.username=? AND u.must_change_password=0 AND "
                             "(u.role='admin' OR (u.role='teacher' AND EXISTS (SELECT 1 FROM user_features f "
                             "WHERE f.user_id=u.id AND f.feature_key='whiteboard')))",
                             (row['owner_id'], row['owner_name'])).fetchone()
        if not owner or row['closed'] or row['expires_at'] <= time.time():
            raise BoardError(404, 'room_unavailable')
    return row


def _participant(conn, room_id, token):
    row = conn.execute('SELECT * FROM whiteboard_participants WHERE room_id=? AND token_hash=?', (room_id, _token(token))).fetchone()
    if row is None or row['status'] == 'removed':
        raise BoardError(404, 'room_unavailable')
    return row


def _view(conn, room, actor, revision, participant=None):
    closed = bool(room['closed'] or room['expires_at'] <= time.time())
    result = {'id': room['id'], 'revision': room['revision'], 'closed': closed, 'enabled': bool(room['enabled']),
              'class_session_id': room['class_session_id'], 'class_title': room['class_title'], 'close_reason': room['close_reason'],
              'expires_at': room['expires_at'], 'server_time': int(time.time()), 'actor': actor,
              'status': participant['status'] if participant else 'teacher',
              'can_write': not closed and (participant is None or (participant['status'] == 'approved' and bool(room['enabled'])))}
    if participant is not None and participant['status'] != 'approved':
        return result  # Admission is required even to see the document.
    if revision < 0 or revision > room['revision']:
        result['document'] = json.loads(room['document'])
    elif revision != room['revision']:
        rows = conn.execute('SELECT seq,payload FROM whiteboard_room_ops WHERE room_id=? AND seq>? ORDER BY seq LIMIT 101',
                            (room['id'], revision)).fetchall()
        if len(rows) > 100 or len(rows) != room['revision'] - revision:
            result['document'] = json.loads(room['document'])
        else:
            result['operations'] = [{'seq': row['seq'], **json.loads(row['payload'])} for row in rows]
    if participant is None:
        result['participants'] = [dict(row) for row in conn.execute(
            'SELECT id,name,status FROM whiteboard_participants WHERE room_id=? ORDER BY created_at,id', (room['id'],))]
    return result


def list_rooms(scope):
    with get_db() as conn:
        rows = conn.execute('SELECT id,owner_name,closed,enabled,created_at,expires_at,class_session_id,class_title,class_created_at,close_reason FROM whiteboard_rooms' +
                            ('' if scope is None else ' WHERE owner_name=?') + ' ORDER BY created_at DESC LIMIT 100',
                            () if scope is None else (scope,)).fetchall()
        results = [_class_status(conn, row) for row in rows]
    for result in results:
        result.pop('class_created_at', None)
        result.pop('invite_hash', None)
    return results


def create_room(board_id, expected_revision, scope, user, class_session_id=None):
    # Recheck source and quota in the same write transaction.
    now = int(time.time())
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        source = conn.execute("SELECT * FROM whiteboards WHERE id=? AND deleted_at=''", (board_id,)).fetchone()
        if source is None or (scope is not None and source['created_by'] != scope):
            raise BoardError(404, 'whiteboard_not_found')
        if source['revision'] != expected_revision:
            raise BoardError(409, 'whiteboard_revision_conflict')
        session = None
        expires_at = now + 86400
        if class_session_id is not None:
            if type(class_session_id) is not int or class_session_id < 1:
                raise BoardError(422, 'invalid_class_session')
            session = conn.execute('SELECT * FROM class_sessions WHERE id=?', (class_session_id,)).fetchone()
            if session is None or (scope is not None and session['created_by'] != scope):
                raise BoardError(404, 'class_session_not_found')
            deadline = _class_deadline(session)
            if session['status'] != 'active' or (deadline is not None and deadline <= now):
                raise BoardError(409, 'class_session_ended')
            if deadline is not None:
                expires_at = min(expires_at, int(deadline))
        # Retain ended/expired copies for seven days for explicit library export.
        stale = [r[0] for r in conn.execute('SELECT id FROM whiteboard_rooms WHERE expires_at<?', (now - 7 * 86400,))]
        for room_id in stale:
            conn.execute('DELETE FROM whiteboard_room_ops WHERE room_id=?', (room_id,))
            conn.execute('DELETE FROM whiteboard_participants WHERE room_id=?', (room_id,))
            conn.execute('DELETE FROM whiteboard_rooms WHERE id=?', (room_id,))
        if conn.execute('SELECT COUNT(*) FROM whiteboard_rooms WHERE owner_id=?', (user['user_id'],)).fetchone()[0] >= 10:
            raise BoardError(413, 'room_limit')
        room_id = secrets.token_hex(16)
        conn.execute('INSERT INTO whiteboard_rooms(id,owner_id,owner_name,source_id,document,created_at,expires_at,class_session_id,class_title,class_created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
                     (room_id, user['user_id'], user['sub'], board_id, source['document'], now, expires_at,
                      class_session_id, (session['title'] or session['class_name'] or '课堂') if session else '', session['created_at'] if session else ''))
        conn.commit()
    return {'id': room_id}


def read_room(room_id, scope, user, revision=-1, token=None):
    with get_db() as conn:
        conn.execute('BEGIN')
        room = _room(conn, room_id, scope, token is not None)
        participant = _participant(conn, room_id, token) if token is not None else None
        actor = 'p:' + participant['id'] if participant else 't:' + str(user['user_id'])
        return _view(conn, room, actor, revision, participant)


def manage_room(room_id, scope, action, participant_id=''):
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        room = _room(conn, room_id, scope)
        if action == 'delete':
            if not room['closed'] and room['expires_at'] > time.time():
                raise BoardError(409, 'close_room_before_delete')
            conn.execute('DELETE FROM whiteboard_room_ops WHERE room_id=?', (room_id,))
            conn.execute('DELETE FROM whiteboard_participants WHERE room_id=?', (room_id,))
            conn.execute('DELETE FROM whiteboard_rooms WHERE id=?', (room_id,))
        elif action == 'close':
            conn.execute("UPDATE whiteboard_rooms SET closed=1,enabled=0,invite_hash='',close_reason=CASE WHEN close_reason='' THEN 'teacher_closed' ELSE close_reason END WHERE id=?", (room_id,))
        else:
            if room['closed'] or room['expires_at'] <= time.time():
                raise BoardError(409, 'room_closed')
            if action in ('enable', 'pause'):
                conn.execute('UPDATE whiteboard_rooms SET enabled=? WHERE id=?', (int(action == 'enable'), room_id))
            elif action in ('approve', 'remove'):
                # A removed participant cannot be silently re-admitted.
                conn.execute("UPDATE whiteboard_participants SET status=? WHERE room_id=? AND id=? AND status!='removed'",
                             ('approved' if action == 'approve' else 'removed', room_id, participant_id))
            elif action == 'invite':
                token = secrets.token_urlsafe(32)
                conn.execute('UPDATE whiteboard_rooms SET invite_hash=? WHERE id=?', (_hash(token), room_id))
                conn.commit()
                return {'token': token}
            else:
                raise BoardError(422, 'invalid_room_action')
        conn.commit()
    return {'ok': True}


def join_room(room_id, invitation, participant_token, name):
    invitation_hash, participant_hash = _token(invitation), _token(participant_token)
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 32 or any(ord(c) < 32 for c in name):
        raise BoardError(422, 'invalid_participant_name')
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        room = _room(conn, room_id, guest=True)
        if not secrets.compare_digest(room['invite_hash'], invitation_hash):
            raise BoardError(404, 'room_unavailable')
        previous = conn.execute('SELECT * FROM whiteboard_participants WHERE room_id=? AND token_hash=?', (room_id, participant_hash)).fetchone()
        if previous:
            if previous['status'] == 'removed':
                raise BoardError(404, 'room_unavailable')
            return {'ok': True}
        if conn.execute('SELECT COUNT(*) FROM whiteboard_participants WHERE room_id=?', (room_id,)).fetchone()[0] >= 64:
            raise BoardError(413, 'room_participant_limit')
        conn.execute('INSERT INTO whiteboard_participants(id,room_id,token_hash,name,created_at) VALUES(?,?,?,?,?)',
                     (secrets.token_hex(16), room_id, participant_hash, name.strip(), int(time.time())))
        conn.commit()
    return {'ok': True}


def apply_operation(room_id, scope, user, payload, token=None):
    if not isinstance(payload, dict) or not valid_id(payload.get('op_id')) or payload.get('kind') not in ('add', 'undo', 'clear'):
        raise BoardError(422, 'invalid_room_operation')
    encoded_request = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    if len(encoded_request.encode('utf-8')) > 256 * 1024:
        raise BoardError(413, 'room_operation_too_large')
    digest = _hash(encoded_request)
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        room = _room(conn, room_id, scope, token is not None)
        participant = _participant(conn, room_id, token) if token is not None else None
        if room['closed'] or room['expires_at'] <= time.time() or (participant and (participant['status'] != 'approved' or not room['enabled'])):
            raise BoardError(403, 'room_writing_paused')
        actor = 'p:' + participant['id'] if participant else 't:' + str(user['user_id'])
        previous = conn.execute('SELECT * FROM whiteboard_room_ops WHERE room_id=? AND actor=? AND op_id=?',
                                (room_id, actor, payload['op_id'])).fetchone()
        if previous:
            if previous['request_hash'] != digest:
                raise BoardError(409, 'room_operation_conflict')
            return {'ok': True, 'seq': previous['seq']}
        if room['revision'] >= 2000:
            raise BoardError(413, 'room_operation_limit')
        document = json.loads(room['document'])
        kind = payload['kind']
        if kind == 'add':
            stroke = payload.get('stroke')
            try:
                single, _ = normalize_document({**document, 'strokes': [stroke]})
            except ValueError as exc:
                raise BoardError(422, 'invalid_whiteboard_stroke') from exc
            stroke = single['strokes'][0]
            if participant and stroke['tool'] != 'pen':
                raise BoardError(403, 'student_pen_only')
            # IDs cannot be reused after undo/clear, so undo ownership is stable.
            previous_add = conn.execute("SELECT 1 FROM whiteboard_room_ops WHERE room_id=? AND kind='add' AND stroke_id=?",
                                        (room_id, stroke['id'])).fetchone()
            if any(s['id'] == stroke['id'] for s in document['strokes']) or previous_add:
                raise BoardError(409, 'stroke_exists')
            operation = {'kind': 'add', 'stroke': stroke}
            document['strokes'].append(stroke)
        elif kind == 'undo':
            ids = {s['id'] for s in document['strokes']}
            own = conn.execute("SELECT stroke_id FROM whiteboard_room_ops WHERE room_id=? AND actor=? AND kind='add' ORDER BY seq DESC", (room_id, actor)).fetchall()
            stroke_id = next((r['stroke_id'] for r in own if r['stroke_id'] in ids), None)
            if stroke_id is None:
                raise BoardError(409, 'nothing_to_undo')
            document['strokes'] = [s for s in document['strokes'] if s['id'] != stroke_id]
            operation = {'kind': 'remove', 'stroke_id': stroke_id}
        else:
            if participant:
                raise BoardError(403, 'teacher_only')
            document['strokes'] = []
            operation = {'kind': 'clear'}
        try:
            _, encoded = normalize_document(document)
        except ValueError as exc:
            raise BoardError(413, 'room_document_limit') from exc
        op_json = json.dumps(operation, ensure_ascii=False, separators=(',', ':'))
        used = conn.execute('SELECT COALESCE(SUM(length(CAST(payload AS BLOB))),0) FROM whiteboard_room_ops WHERE room_id=?', (room_id,)).fetchone()[0]
        if used + len(op_json.encode('utf-8')) > 10 * 1024 * 1024:
            raise BoardError(413, 'room_operation_limit')
        seq = room['revision'] + 1
        conn.execute('INSERT INTO whiteboard_room_ops(room_id,seq,actor,op_id,request_hash,payload,kind,stroke_id) VALUES(?,?,?,?,?,?,?,?)',
                     (room_id, seq, actor, payload['op_id'], digest, op_json, operation['kind'], operation.get('stroke', {}).get('id', '')))
        conn.execute('UPDATE whiteboard_rooms SET document=?,revision=? WHERE id=?', (encoded, seq, room_id))
        conn.commit()
    return {'ok': True, 'seq': seq}


def export_room(room_id, scope, user):
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        room = _room(conn, room_id, scope)
        if not room['closed'] and room['expires_at'] > time.time():
            raise BoardError(409, 'close_room_before_export')
        # Freeze a dynamically expired room before exporting. A later schedule
        # edit must not resume writing into a document already exported as final.
        conn.execute("UPDATE whiteboard_rooms SET closed=1,enabled=0,invite_hash='',close_reason=? WHERE id=?",
                     (room['close_reason'] or 'expired', room_id))
        document = json.loads(room['document'])
        conn.commit()
    document['title'] = (document['title'][:90] + ' · 协作成果')
    # Fixed destination/request makes retries safe after an uncertain response.
    return save_board(room_id + '_result_' + str(user['user_id']),
                      {'request_id': room_id, 'expected_revision': 0, 'document': document}, scope, user['sub'])
