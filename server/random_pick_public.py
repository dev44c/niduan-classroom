"""Persistent public reveal progress for the existing random-pick activity."""
import json
import time
import secrets
from datetime import datetime
from .db.models import get_db


def validate_class(db, class_id, owner):
    if not class_id: return
    row = db.execute('SELECT status,created_by,expires_at FROM class_sessions WHERE id=?', (class_id,)).fetchone()
    if row is None or row['status'] != 'active' or row['created_by'] != owner:
        raise ValueError('请选择本人正在进行的课堂')
    if row['expires_at'] and datetime.fromisoformat(row['expires_at']).timestamp() <= time.time():
        raise ValueError('课堂已到期')


def validate_binding(class_id, owner):
    if class_id:
        with get_db() as db: validate_class(db, class_id, owner)


def teacher_snapshot(class_id, owner):
    with get_db() as db:
        validate_class(db, class_id, owner)
        return snapshot(db, owner, class_id)


def save_bound_draw(db, work_fn, candidate_fn, *, class_id, owner, round_key, title, groups, skip, roster=False, start_request=None):
    from .db.crud import create_classroom_interaction_session
    validate_class(db, class_id, owner)
    work = work_fn(db)
    info = work['info']
    picked = [candidate_fn(pid, work) for pid in work['draw_ids']]
    round_info = {'round_no':info['round_no'], 'pool_count':len(info['pool']),
                  'picked_count':len(work['picked_after']), 'reset':bool(info['reset']), 'reset_reason':info['reset_reason']}
    public_meta = draw_metadata(class_id, len(work['picked_after']), picked, skip)
    if start_request: public_meta['public_draw']['start_request'] = start_request
    extras = {'pick_round_key':round_key, 'pick_round':round_info, **public_meta,
              'picked_snapshot':{p['id']:p for p in picked}}
    if roster: extras.update(roster_pick=True, students=work['meta'])
    session = create_classroom_interaction_session(session_type='random_pick', title=title,
        options=work['picked_after'], target_device_ids=info['pool'], target_group_ids=groups,
        created_by=owner, extras=extras, connection=db)
    return {**work, 'session':session, 'public_meta':public_meta}


def persist_bound_draw(work_fn, candidate_fn, **kwargs):
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE')
        try:
            result = save_bound_draw(db, work_fn, candidate_fn, **kwargs)
            db.commit()
            return result
        except Exception:
            db.rollback()
            raise


def draw_metadata(class_id, draw_no, picked, skip):
    return {'teaching_class_id':class_id, 'public_draw':{
        'draw_no':draw_no, 'draw_id':secrets.token_urlsafe(24), 'started_at':time.time(),
        'revealed_count':len(picked) if skip else 0,
        'picked':[{'id':str(p['id']), 'name':str(p['name'])[:100]} for p in picked[:5]]}}


def reveal(db, session_id, owner, draw_no, count, draw_id=''):
    own = not db.in_transaction
    if own: db.execute('BEGIN IMMEDIATE')
    try:
        row = db.execute("SELECT extras_json FROM classroom_interactions WHERE id=? AND session_type='random_pick' AND created_by=?",
                         (session_id, owner)).fetchone()
        if row:
            extras = json.loads(row['extras_json'])
            draw = extras.get('public_draw')
            if (isinstance(draw, dict) and draw_no > 0 and draw_no == draw.get('draw_no')
                    and (not draw.get('draw_id') or draw_id == draw['draw_id'])):
                draw['revealed_count'] = max(draw.get('revealed_count',0), min(count, len(draw.get('picked',[]))))
                db.execute('UPDATE classroom_interactions SET extras_json=? WHERE id=?',
                           (json.dumps(extras, ensure_ascii=False), session_id))
        if own: db.commit()
    except Exception:
        if own: db.rollback()
        raise


def persist_reveal(session_id, owner, draw_no, count, draw_id=''):
    with get_db() as db: reveal(db, session_id, owner, draw_no, count, draw_id)


def snapshot(db, owner, class_id):
    row = db.execute("SELECT id,title,extras_json FROM classroom_interactions WHERE session_type='random_pick' "
                     "AND created_by=? AND json_extract(extras_json,'$.teaching_class_id')=? "
                     "ORDER BY json_extract(extras_json,'$.public_draw.started_at') DESC,id DESC LIMIT 1",
                     (owner,class_id)).fetchone()
    if not row: return {'activity':None}
    extras = json.loads(row['extras_json'])
    draw = extras.get('public_draw')
    if not isinstance(draw, dict): return {'activity':None}
    picked = draw.get('picked', [])[:5]
    count = max(0, min(int(draw.get('revealed_count',0)), len(picked)))
    return {'activity':{'session_id':row['id'], 'title':row['title'], 'draw_no':draw['draw_no'],
            'draw_id':draw.get('draw_id',''),
            'round_no':extras.get('pick_round',{}).get('round_no',1), 'started_at':draw['started_at'],
            'phase':'revealed' if count == len(picked) else 'waiting', 'total':len(picked),
            'picked':[{'id':p['id'],'name':p['name']} for p in picked[:count]]}}
