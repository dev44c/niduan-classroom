"""Bounded, JSON-only protocol for a student UI host. Never carries credentials."""
from __future__ import annotations

import base64
import json
import struct

MAX_FRAME = 1024 * 1024
MAX_STATE = 32 * 1024 * 1024
CHUNK_SIZE = 64 * 1024
MAX_PENDING = 64


def message(generation: str, kind: str, request_id: int, op: str, payload: dict) -> dict:
    return dict(version=1, generation=generation, kind=kind, id=request_id, op=op, payload=payload)


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError('nonfinite number')


def json_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')


def parse_json(data: bytes):
    try:
        return json.loads(data, object_pairs_hook=_pairs, parse_constant=_reject_constant)
    except (UnicodeError, RecursionError, json.JSONDecodeError) as exc:
        raise ValueError('invalid JSON') from exc


def validate(value: dict) -> None:
    if not isinstance(value, dict) or set(value) != {'version', 'generation', 'kind', 'id', 'op', 'payload'}:
        raise ValueError('invalid envelope')
    if type(value['version']) is not int or value['version'] != 1:
        raise ValueError('unsupported version')
    if type(value['id']) is not int or not 0 <= value['id'] < 2**53:
        raise ValueError('invalid request id')
    if value['kind'] not in ('request', 'reply', 'event'):
        raise ValueError('invalid kind')
    for field in ('generation', 'op'):
        if not isinstance(value[field], str) or not 1 <= len(value[field]) <= 128:
            raise ValueError('invalid identifier')
    if not isinstance(value['payload'], dict):
        raise ValueError('invalid payload')


def encode_frame(value: dict) -> bytes:
    validate(value)
    data = json_bytes(value)
    if not 0 < len(data) <= MAX_FRAME:
        raise ValueError('frame too large')
    return struct.pack('<I', len(data)) + data


def decode_frame(frame: bytes) -> dict:
    if len(frame) < 4:
        raise ValueError('truncated header')
    size, = struct.unpack('<I', frame[:4])
    if not 0 < size <= MAX_FRAME or len(frame) != size + 4:
        raise ValueError('invalid frame length')
    value = parse_json(frame[4:])
    validate(value)
    return value


def snapshot_messages(generation: str, sequence: int, state: dict):
    raw = json_bytes(state)
    if len(raw) > MAX_STATE:
        raise ValueError('state too large')
    for offset in range(0, len(raw), CHUNK_SIZE):
        yield message(generation, 'event', 0, 'snapshot', {
            'sequence': sequence, 'offset': offset, 'total': len(raw),
            'data': base64.b64encode(raw[offset:offset + CHUNK_SIZE]).decode('ascii'),
        })


def reply_messages(generation: str, request_id: int, op: str, result: dict):
    single = message(generation, 'reply', request_id, op, result)
    raw = json_bytes(single)
    if len(raw) <= MAX_FRAME:
        yield single
        return
    for chunk in snapshot_messages(generation, request_id, result):
        yield message(generation, 'reply', request_id, 'reply_chunk', chunk['payload'])


class SnapshotAssembler:
    def __init__(self):
        self.sequence = -1
        self.total = 0
        self.buffer = bytearray()

    def feed(self, payload: dict) -> dict | None:
        seq, offset, total = (payload[k] for k in ('sequence', 'offset', 'total'))
        if any(type(v) is not int for v in (seq, offset, total)) or not 0 < total <= MAX_STATE:
            raise ValueError('invalid snapshot size')
        if offset == 0:
            if seq <= self.sequence:
                raise ValueError('stale snapshot')
            self.sequence, self.total, self.buffer = seq, total, bytearray()
        if seq != self.sequence or total != self.total or offset != len(self.buffer):
            raise ValueError('out of order snapshot')
        data = base64.b64decode(payload['data'], validate=True)
        if not 0 < len(data) <= CHUNK_SIZE or offset + len(data) > total:
            raise ValueError('invalid snapshot chunk')
        self.buffer.extend(data)
        if len(self.buffer) == total:
            state = parse_json(bytes(self.buffer))
            self.buffer.clear()
            if not isinstance(state, dict):
                raise ValueError('invalid state')
            return state
        return None
