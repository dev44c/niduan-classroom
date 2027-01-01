"""Creator-scoped boards with atomic revision checks and retry recognition."""
import hashlib
import json
from contextlib import nullcontext
from datetime import datetime, timezone

from .models import get_db
from ..whiteboard import normalize_document, valid_id


class BoardError(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code
        super().__init__(code)


def _visible(row, created_by):
    return row is not None and (created_by is None or row["created_by"] == created_by)


def _item(row, document=False):
    result = {key: row[key] for key in ("id", "title", "revision", "created_by", "created_at", "updated_at")}
    if document:
        result["document"] = json.loads(row["document"])
    return result


def list_boards(created_by, limit=50, offset=0, *, connection=None):
    where, args = (" WHERE deleted_at=''", []) if created_by is None else (" WHERE deleted_at='' AND created_by=?", [created_by])
    with (nullcontext(connection) if connection is not None else get_db()) as conn:
        total = conn.execute("SELECT COUNT(*) FROM whiteboards" + where, args).fetchone()[0]
        rows = conn.execute("SELECT id,title,revision,created_by,created_at,updated_at FROM whiteboards" + where
                            + " ORDER BY updated_at DESC,id LIMIT ? OFFSET ?", [*args, limit, offset]).fetchall()
    return {"items": [_item(row) for row in rows], "total": total}


def get_board(board_id, created_by, *, connection=None):
    with (nullcontext(connection) if connection is not None else get_db()) as conn:
        row = conn.execute("SELECT * FROM whiteboards WHERE id=?", (board_id,)).fetchone()
    if not _visible(row, created_by) or row["deleted_at"]:
        raise BoardError(404, "whiteboard_not_found")
    return _item(row, document=True)


def save_board(board_id, payload, created_by, actor, *, connection=None):
    if (not valid_id(board_id) or not isinstance(payload, dict) or not valid_id(payload.get("request_id"))
            or type(payload.get("expected_revision")) is not int or payload["expected_revision"] < 0):
        raise BoardError(422, "invalid_whiteboard_request")
    try:
        document, encoded = normalize_document(payload.get("document"))
    except ValueError as exc:
        raise BoardError(422, str(exc)) from exc
    expected, request_id = payload["expected_revision"], payload["request_id"]
    digest = hashlib.sha256((str(expected) + ":" + encoded).encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc).isoformat()
    with (nullcontext(connection) if connection is not None else get_db()) as conn:
        # Serialize read/check/write and quota check in one transaction. No await
        # occurs within this sync function; callers offload the entire operation.
        if connection is None:
            conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM whiteboards WHERE id=?", (board_id,)).fetchone()
        if row is not None and (not _visible(row, created_by) or row["deleted_at"]):
            raise BoardError(404, "whiteboard_not_found")
        if row is not None and row["last_request_id"] == request_id:
            if row["last_request_hash"] != digest:
                raise BoardError(409, "whiteboard_request_conflict")
            return _item(row, document=True)
        if row is None and expected != 0:
            raise BoardError(404, "whiteboard_not_found")
        if row is not None and row["revision"] != expected:
            raise BoardError(409, "whiteboard_revision_conflict")
        owner = row["created_by"] if row else actor
        count, size = conn.execute("SELECT COUNT(*),COALESCE(SUM(length(CAST(document AS BLOB))),0) "
                                   "FROM whiteboards WHERE created_by=? AND deleted_at=''", (owner,)).fetchone()
        old_size = len(row["document"].encode("utf-8")) if row else 0
        if (row is None and count >= 100) or size - old_size + len(encoded.encode("utf-8")) > 50 * 1024 * 1024:
            raise BoardError(413, "whiteboard_storage_limit")
        if row is None:
            conn.execute("INSERT INTO whiteboards (id,title,document,revision,created_by,created_at,updated_at,last_request_id,last_request_hash) "
                         "VALUES (?,?,?,1,?,?,?,?,?)",
                         (board_id, document["title"], encoded, actor, now, now, request_id, digest))
        else:
            conn.execute("UPDATE whiteboards SET title=?,document=?,revision=revision+1,updated_at=?,last_request_id=?,last_request_hash=? WHERE id=?",
                         (document["title"], encoded, now, request_id, digest, board_id))
        result = conn.execute("SELECT * FROM whiteboards WHERE id=?", (board_id,)).fetchone()
        if connection is None:
            conn.commit()
    return _item(result, document=True)


def delete_board(board_id, expected_revision, created_by):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM whiteboards WHERE id=?", (board_id,)).fetchone()
        if not _visible(row, created_by):
            raise BoardError(404, "whiteboard_not_found")
        if row["deleted_at"]:
            return
        if row["revision"] != expected_revision:
            raise BoardError(409, "whiteboard_revision_conflict")
        # Keep the identity to prevent a delayed revision-zero create from
        # resurrecting a deleted document; release its content quota immediately.
        conn.execute("UPDATE whiteboards SET deleted_at=?,document='{}',revision=revision+1 WHERE id=?",
                     (datetime.now(timezone.utc).isoformat(), board_id))
        conn.commit()
