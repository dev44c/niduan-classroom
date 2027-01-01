"""Strict requests bound to one authenticated socket, never queued or rerouted.

This is transport isolation, not teacher authorization. A teaching capability
must still be validated by the server for every future teaching operation.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import math
import threading
import uuid
from dataclasses import dataclass, field


class BindingUnavailable(RuntimeError):
    """Stable, credential-free reason for refusing a connection binding."""


@dataclass(frozen=True, eq=False)
class ChannelBinding:
    origin: str
    generation: int
    _owner: object = field(repr=False)
    _socket: object = field(repr=False)
    _session: object = field(repr=False)
    _loop: object = field(repr=False)


def channel_is_current(owner, binding):
    return (isinstance(binding, ChannelBinding) and binding._owner is owner
            and binding.origin == owner.origin and binding.generation == owner._connection_generation
            and owner._running and owner._connected and owner._ws is binding._socket
            and owner._hmac_session is binding._session and owner._loop is binding._loop
            and binding._socket is not None and binding._session is not None
            and binding._loop is not None and binding._loop.is_running())


def capture_channel(owner):
    binding = ChannelBinding(owner.origin, owner._connection_generation, owner, owner._ws, owner._hmac_session, owner._loop)
    if not channel_is_current(owner, binding):
        raise BindingUnavailable('connection_unavailable')
    return binding


def failure(code, delivery='not_sent'):
    return {'ok': False, 'error': code, 'delivery': delivery}


async def _request(owner, binding, message, timeout, guard, encode):
    request_id = str(uuid.uuid4())
    future = None
    attempted = False

    def current():
        return channel_is_current(owner, binding) and guard()

    async def send_and_receive():
        nonlocal future, attempted
        if not current():
            return failure('binding_expired')
        if len(owner._pending_requests) >= 64:
            return failure('too_many_pending_requests')
        # The per-attempt transport ID is independent from the business request
        # ID in data. Caller-owned objects and retry payloads are not mutated.
        wire = {**message, 'request_id': request_id}
        payload = json.dumps(wire, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        sealed = encode(binding._session, payload)
        if not current():
            return failure('binding_expired')
        future = binding._loop.create_future()
        owner._pending_requests[request_id] = future
        attempted = True
        # Capture the socket and crypto session, rather than reading mutable
        # owner._ws after a reconnect or during a delayed event-loop callback.
        await binding._socket.send(sealed)
        result = await future
        if not current():
            return failure('binding_expired', 'unknown')
        if not isinstance(result, dict):
            return failure('invalid_response', 'unknown')
        return {'ok': True, 'delivery': 'acknowledged', 'response': result}

    try:
        return await asyncio.wait_for(send_and_receive(), timeout)
    except asyncio.TimeoutError:
        return failure('request_timeout', 'unknown' if attempted else 'not_sent')
    except asyncio.CancelledError:
        raise
    except Exception:
        # Socket/codec exception text can contain addresses or message content.
        return failure('transport_error', 'unknown' if attempted else 'not_sent')
    finally:
        if future is not None:
            if owner._pending_requests.get(request_id) is future:
                owner._pending_requests.pop(request_id, None)
            if not future.done():
                future.cancel()


def request_bound_sync(owner, binding, message, *, timeout, guard, encode):
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 30:
        return failure('invalid_timeout')
    if not channel_is_current(owner, binding) or not guard():
        return failure('binding_expired')
    if owner._thread is threading.current_thread():
        return failure('connector_thread_request_forbidden')
    try:
        if asyncio.get_running_loop() is binding._loop:
            return failure('connector_thread_request_forbidden')
    except RuntimeError:
        pass
    try:
        if not isinstance(message, dict):
            return failure('invalid_message')
        serialized = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        limit = 256 * 1024
        if (message.get('type') == 'sync' and message.get('module') == 'teaching'
                and message.get('action') == 'whiteboard.save'):
            limit = 2 * 1024 * 1024 + 8192
        if len(serialized.encode('utf-8')) > limit:
            return failure('message_too_large')
        snapshot = json.loads(serialized)
    except (ValueError, TypeError, OverflowError, RecursionError):
        return failure('invalid_message')
    coroutine = _request(owner, binding, snapshot, float(timeout), guard, encode)
    try:
        future = asyncio.run_coroutine_threadsafe(coroutine, binding._loop)
    except Exception:
        coroutine.close()
        return failure('connection_unavailable')
    try:
        return future.result(timeout=float(timeout) + 0.5)
    except concurrent.futures.TimeoutError:
        future.cancel()
        # A blocked loop can race cancellation with sending. Do not claim the
        # server rejected the operation or safely route it elsewhere.
        return failure('request_timeout', 'unknown')
    except Exception:
        future.cancel()
        return failure('transport_error', 'unknown')
