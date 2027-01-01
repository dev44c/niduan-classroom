"""Teacher whiteboard library on the currently connected classroom server."""
import json
import logging

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from ..authz import require_user_feature
from ..db.aio import run_db
from ..db import whiteboard_crud as crud
from ..db import whiteboard_shares as shares
from ..license_guard import has_feature
from ..scoping import creator_filter_for, current_username
from ..whiteboard import MAX_DOCUMENT_BYTES
from .whiteboard_rooms import router as rooms_router

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/whiteboards", tags=["教学白板"])
require_whiteboard = require_user_feature("whiteboard")


@router.post("/shared/view")
async def view_shared_whiteboard(x_whiteboard_share: str = Header(""), revision: int = Query(0, ge=0)):
    headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
    try:
        if not has_feature("whiteboard"):
            raise crud.BoardError(404, "share_unavailable")
        def _work():
            result = shares.view_share(x_whiteboard_share, revision)
            return JSONResponse({"ok": True, **result}, headers=headers)
        return await run_db(_work)
    except crud.BoardError:
        return JSONResponse({"detail": {"code": "share_unavailable"}}, status_code=404, headers=headers)


@router.post("/{board_id}/shares")
async def create_whiteboard_share(board_id: str, expected_revision: int = Query(..., ge=1),
                                  mode: str = Query("snapshot"), duration: int = Query(3600),
                                  current_user: dict = Depends(require_whiteboard)):
    item = await _call(shares.create_share, board_id, creator_filter_for(current_user), current_user,
                       expected_revision, mode, duration)
    return JSONResponse({"ok": True, "item": item}, headers={"Cache-Control": "no-store"})


@router.get("/{board_id}/shares")
async def list_whiteboard_shares(board_id: str, current_user: dict = Depends(require_whiteboard)):
    return {"ok": True, "items": await _call(shares.list_shares, board_id, creator_filter_for(current_user))}


@router.delete("/{board_id}/shares/{share_id}")
async def revoke_whiteboard_share(board_id: str, share_id: str, current_user: dict = Depends(require_whiteboard)):
    await _call(shares.revoke_share, board_id, share_id, creator_filter_for(current_user))
    return {"ok": True}


async def _call(fn, *args):
    try:
        return await run_db(fn, *args)
    except crud.BoardError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code}) from exc


@router.get("")
async def list_whiteboards(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=1000000),
                          current_user: dict = Depends(require_whiteboard)):
    return {"ok": True, **await _call(crud.list_boards, creator_filter_for(current_user), limit, offset)}


@router.get("/{board_id}")
async def get_whiteboard(board_id: str, current_user: dict = Depends(require_whiteboard)):
    return {"ok": True, "item": await _call(crud.get_board, board_id, creator_filter_for(current_user))}


@router.put("/{board_id}")
async def save_whiteboard(board_id: str, request: Request, current_user: dict = Depends(require_whiteboard)):
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_DOCUMENT_BYTES + 4096:
            raise HTTPException(413, detail={"code": "whiteboard_document_too_large"})
        body.extend(chunk)
    try:
        payload = await run_db(json.loads, body)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise HTTPException(422, detail={"code": "invalid_whiteboard_json"}) from exc
    item = await _call(crud.save_board, board_id, payload, creator_filter_for(current_user), current_username(current_user))
    logger.info("whiteboard saved id=%s revision=%s actor=%s", item["id"], item["revision"], current_username(current_user))
    return {"ok": True, "item": item}


@router.delete("/{board_id}")
async def delete_whiteboard(board_id: str, expected_revision: int = Query(..., ge=1),
                            current_user: dict = Depends(require_whiteboard)):
    await _call(crud.delete_board, board_id, expected_revision, creator_filter_for(current_user))
    logger.info("whiteboard deleted id=%s actor=%s", board_id, current_username(current_user))
    return {"ok": True}


# Export one aggregate router so existing app registration covers both APIs.
_boards_router = router
router = APIRouter()
router.include_router(_boards_router)
router.include_router(rooms_router)
