"""Read-only, expiring capabilities. Raw tokens are never persisted."""
import hashlib
import json
import re
import secrets
import time

from .models import get_db
from .whiteboard_crud import BoardError, _visible


def _board(conn, board_id, scope):
    row = conn.execute("SELECT * FROM whiteboards WHERE id=?", (board_id,)).fetchone()
    if not _visible(row, scope) or row["deleted_at"]:
        raise BoardError(404, "whiteboard_not_found")
    return row


def _metadata(row):
    return {key: row[key] for key in ("id", "mode", "revision", "created_at", "expires_at")}


def create_share(board_id, scope, user, expected_revision, mode, duration):
    if mode not in ("snapshot", "live") or duration not in (900, 3600, 86400):
        raise BoardError(422, "invalid_share_options")
    now = int(time.time())
    token, share_id = secrets.token_urlsafe(32), secrets.token_hex(16)
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        board = _board(conn, board_id, scope)
        if board["revision"] != expected_revision:
            raise BoardError(409, "whiteboard_revision_conflict")
        # Global expiry cleanup bounds expired snapshots without a background job.
        conn.execute("DELETE FROM whiteboard_shares WHERE expires_at<=?", (now,))
        count = conn.execute("SELECT COUNT(*) FROM whiteboard_shares WHERE board_id=?", (board_id,)).fetchone()[0]
        size = conn.execute("SELECT COALESCE(SUM(length(CAST(snapshot AS BLOB))),0) FROM whiteboard_shares WHERE issuer_id=?",
                            (user["user_id"],)).fetchone()[0]
        snapshot = board["document"] if mode == "snapshot" else ""
        issuer_count = conn.execute("SELECT COUNT(*) FROM whiteboard_shares WHERE issuer_id=?", (user["user_id"],)).fetchone()[0]
        if count >= 10 or issuer_count >= 100 or size + len(snapshot.encode("utf-8")) > 20 * 1024 * 1024:
            raise BoardError(413, "whiteboard_share_limit")
        conn.execute("INSERT INTO whiteboard_shares (id,board_id,token_hash,issuer_id,issuer_name,mode,snapshot,revision,created_at,expires_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (share_id, board_id, hashlib.sha256(token.encode()).hexdigest(), user["user_id"], user["sub"],
                      mode, snapshot, board["revision"], now, now + duration))
        row = conn.execute("SELECT * FROM whiteboard_shares WHERE id=?", (share_id,)).fetchone()
        conn.commit()
    return {**_metadata(row), "token": token}


def list_shares(board_id, scope):
    with get_db() as conn:
        _board(conn, board_id, scope)
        rows = conn.execute("SELECT * FROM whiteboard_shares WHERE board_id=? AND expires_at>? ORDER BY created_at DESC,id",
                            (board_id, int(time.time()))).fetchall()
    return [_metadata(row) for row in rows]


def revoke_share(board_id, share_id, scope):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _board(conn, board_id, scope)
        conn.execute("DELETE FROM whiteboard_shares WHERE id=? AND board_id=?", (share_id, board_id))
        conn.commit()


def view_share(token, known_revision=0):
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise BoardError(404, "share_unavailable")
    now = int(time.time())
    with get_db() as conn:
        # One read transaction keeps permission, link and board mutually consistent.
        conn.execute("BEGIN")
        row = conn.execute("SELECT s.*,b.document AS current_document,b.revision AS current_revision FROM whiteboard_shares s "
                           "JOIN whiteboards b ON b.id=s.board_id JOIN users u ON u.id=s.issuer_id AND u.username=s.issuer_name "
                           "WHERE s.token_hash=? AND s.expires_at>? AND b.deleted_at='' AND u.must_change_password=0 "
                           "AND (u.role='admin' OR (u.role='teacher' AND b.created_by=u.username AND EXISTS "
                           "(SELECT 1 FROM user_features f WHERE f.user_id=u.id AND f.feature_key='whiteboard')))",
                           (hashlib.sha256(token.encode()).hexdigest(), now)).fetchone()
        if row is None:
            raise BoardError(404, "share_unavailable")
        revision = row["revision"] if row["mode"] == "snapshot" else row["current_revision"]
        result = {"revision": revision, "mode": row["mode"], "expires_at": row["expires_at"], "server_time": now}
        if known_revision != revision:
            result["document"] = json.loads(row["snapshot"] if row["mode"] == "snapshot" else row["current_document"])
    return result
