"""Room management uses teacher auth; temporary participants use separate capabilities."""
import json

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from ..authz import require_user_feature
from ..db.aio import run_db
from ..db import whiteboard_rooms as rooms
from ..db.whiteboard_crud import BoardError
from ..license_guard import has_feature
from ..scoping import creator_filter_for

router = APIRouter(prefix='/api/whiteboard-rooms', tags=['白板协作'])
require_whiteboard = require_user_feature('whiteboard')


async def _body(request):
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 256 * 1024:
            raise HTTPException(413, 'room_operation_too_large')
        body.extend(chunk)
    try:
        result = await run_db(json.loads, body)
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise HTTPException(422, 'invalid_room_request') from exc


async def _call(fn, *args):
    def work():
        try:
            return JSONResponse(fn(*args), headers={'Cache-Control': 'no-store'})
        except BoardError as exc:
            return JSONResponse({'detail': {'code': exc.code}}, status_code=exc.status, headers={'Cache-Control': 'no-store'})
        except (ValueError, OverflowError, RecursionError):
            return JSONResponse({'detail': {'code': 'invalid_room_request'}}, status_code=422, headers={'Cache-Control': 'no-store'})
    return await run_db(work)


def _guest_license():
    if not has_feature('whiteboard'):
        raise HTTPException(404, 'room_unavailable', headers={'Cache-Control': 'no-store'})


@router.get('')
async def list_rooms(user=Depends(require_whiteboard)):
    return await _call(rooms.list_rooms, creator_filter_for(user))


@router.post('')
async def create_room(board_id: str, expected_revision: int = Query(..., ge=1), class_session_id: int | None = Query(None, ge=1), user=Depends(require_whiteboard)):
    return await _call(rooms.create_room, board_id, expected_revision, creator_filter_for(user), user, class_session_id)


@router.get('/class-sessions')
async def class_choices(user=Depends(require_whiteboard)):
    return await _call(rooms.list_class_choices, creator_filter_for(user))


@router.get('/{room_id}')
async def read_room(room_id: str, revision: int = Query(-1, ge=-1, le=2000), user=Depends(require_whiteboard)):
    return await _call(rooms.read_room, room_id, creator_filter_for(user), user, revision)


@router.post('/{room_id}/manage')
async def manage_room(room_id: str, action: str, participant_id: str = '', user=Depends(require_whiteboard)):
    return await _call(rooms.manage_room, room_id, creator_filter_for(user), action, participant_id)


@router.post('/{room_id}/operations')
async def operate(room_id: str, request: Request, user=Depends(require_whiteboard)):
    return await _call(rooms.apply_operation, room_id, creator_filter_for(user), user, await _body(request))


@router.post('/{room_id}/export')
async def export(room_id: str, user=Depends(require_whiteboard)):
    return await _call(rooms.export_room, room_id, creator_filter_for(user), user)


@router.post('/{room_id}/join', dependencies=[Depends(_guest_license)])
async def join(room_id: str, request: Request, x_whiteboard_invite: str = Header(''), x_whiteboard_participant: str = Header('')):
    body = await _body(request)
    return await _call(rooms.join_room, room_id, x_whiteboard_invite, x_whiteboard_participant, body.get('name'))


@router.post('/{room_id}/participant/view', dependencies=[Depends(_guest_license)])
async def participant_view(room_id: str, revision: int = Query(-1, ge=-1, le=2000), x_whiteboard_participant: str = Header('')):
    return await _call(rooms.read_room, room_id, None, None, revision, x_whiteboard_participant)


@router.post('/{room_id}/participant/operations', dependencies=[Depends(_guest_license)])
async def participant_operate(room_id: str, request: Request, x_whiteboard_participant: str = Header('')):
    return await _call(rooms.apply_operation, room_id, None, None, await _body(request), x_whiteboard_participant)
