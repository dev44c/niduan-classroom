"""Local authenticated Windows pipes with cancellable overlapped I/O."""
from __future__ import annotations

import os
import struct
import threading
import time
import uuid

from .ui_process_protocol import MAX_FRAME, decode_frame, encode_frame


def current_identity(pid: int | None = None) -> tuple[int, str]:
    import win32api
    import win32security
    import win32ts
    handle = win32api.OpenProcess(0x1000, False, pid or os.getpid())
    try:
        token = win32security.OpenProcessToken(handle, win32security.TOKEN_QUERY)
        try:
            sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
            return win32ts.ProcessIdToSessionId(pid or os.getpid()), win32security.ConvertSidToStringSid(sid)
        finally:
            token.Close()
    finally:
        handle.Close()


def active_user_identity() -> tuple[int, str]:
    import win32security
    import win32ts
    session = win32ts.WTSGetActiveConsoleSessionId()
    if session in (0, 0xFFFFFFFF):
        raise OSError('no interactive session')
    token = win32ts.WTSQueryUserToken(session)
    try:
        sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        return session, win32security.ConvertSidToStringSid(sid)
    finally:
        token.Close()


def validate_peer(pid: int, identity: tuple[int, str], expected) -> None:
    if (pid != expected.pid or not expected.is_alive()
            or identity != (expected.session_id, expected.user_sid)):
        raise PermissionError('unexpected UI process')


class PipeChannel:
    def __init__(self, handle):
        self._handle = handle
        self._closed = threading.Event()
        self._lifecycle = threading.Lock()
        self._writing = threading.Lock()
        self._reading = threading.Lock()
        self._active = 0

    def _io(self, operation, timeout):
        import pywintypes
        import win32event
        import win32file
        with self._lifecycle:
            if self._closed.is_set():
                raise EOFError('pipe closed')
            self._active += 1
        overlapped = pywintypes.OVERLAPPED()
        overlapped.hEvent = win32event.CreateEvent(None, True, False, None)
        pending = False
        try:
            try:
                result = operation(self._handle, overlapped)
                if result == 535:  # ConnectNamedPipe: client arrived before accept
                    return 0, result
                pending = True
            except pywintypes.error as exc:
                if exc.winerror != 997:  # ERROR_IO_PENDING
                    raise
                result = None
                pending = True
            deadline = time.monotonic() + timeout
            while win32event.WaitForSingleObject(overlapped.hEvent, 50) == 258:
                if self._closed.is_set() or time.monotonic() >= deadline:
                    # CancelIo cancels operations issued by this thread only.
                    win32file.CancelIo(self._handle)
                    try:
                        win32file.GetOverlappedResult(self._handle, overlapped, True)
                    except pywintypes.error:
                        pass
                    pending = False
                    if self._closed.is_set():
                        raise EOFError('pipe closed')
                    raise TimeoutError('pipe timeout')
            count = win32file.GetOverlappedResult(self._handle, overlapped, True)
            pending = False
            return count, result
        finally:
            if pending:
                win32file.CancelIo(self._handle)
                try:
                    win32file.GetOverlappedResult(self._handle, overlapped, True)
                except OSError:
                    pass
            overlapped.hEvent.Close()
            with self._lifecycle:
                self._active -= 1
                if self._closed.is_set() and not self._active and self._handle is not None:
                    self._handle.Close()
                    self._handle = None

    def _read(self, size, deadline):
        import win32file
        data = bytearray()
        while len(data) < size:
            buffer = win32file.AllocateReadBuffer(size - len(data))
            count, _ = self._io(lambda h, o: win32file.ReadFile(h, buffer, o), max(0, deadline - time.monotonic()))
            if count == 0:
                raise EOFError('pipe EOF')
            data.extend(buffer[:count])
        return bytes(data)

    def receive(self, timeout: float = 30) -> dict:
        with self._reading:
            deadline = time.monotonic() + timeout
            header = self._read(4, deadline)
            size, = struct.unpack('<I', header)
            if not 0 < size <= MAX_FRAME:
                raise ValueError('frame too large')
            return decode_frame(header + self._read(size, deadline))

    def send(self, value: dict) -> None:
        import win32file
        data = encode_frame(value)
        with self._writing:
            count, _ = self._io(lambda h, o: win32file.WriteFile(h, data, o), 10)
            if count != len(data):
                raise OSError('short pipe write')

    def close(self):
        self._closed.set()
        with self._lifecycle:
            if not self._active and self._handle is not None:
                self._handle.Close()
                self._handle = None


class UiPipeServer(PipeChannel):
    def __init__(self, name, handle):
        super().__init__(handle)
        self.name = name

    def accept(self, expected, timeout: float = 10) -> PipeChannel:
        import win32pipe
        try:
            self._io(lambda h, o: win32pipe.ConnectNamedPipe(h, o), timeout)
        except OSError as exc:
            if getattr(exc, 'winerror', None) != 535:  # already connected
                raise
        pid = win32pipe.GetNamedPipeClientProcessId(self._handle)
        validate_peer(pid, current_identity(pid), expected)
        return self


def create_ui_pipe(user_sid: str, generation: str) -> UiPipeServer:
    import pywintypes
    import win32pipe
    import win32security
    # Convert first: never interpolate arbitrary SDDL.
    sid = win32security.ConvertSidToStringSid(win32security.ConvertStringSidToSid(user_sid))
    sa = pywintypes.SECURITY_ATTRIBUTES()
    sa.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f'D:P(A;;GA;;;SY)(A;;0x12019b;;;{sid})', 1)
    # Explicit owner lets a low-privilege client authenticate this pipe using
    # its READ_CONTROL grant, without opening the SYSTEM process's token.
    owner_sid = win32security.ConvertStringSidToSid(current_identity()[1])
    sa.SECURITY_DESCRIPTOR.SetSecurityDescriptorOwner(owner_sid, False)
    name = '\\\\.\\pipe\\classroom-chat-' + uuid.uuid4().hex
    handle = win32pipe.CreateNamedPipe(name, 3 | 0x40000000 | 0x00080000,
                                      0x8, 1, 65536, 65536, 0, sa)
    return UiPipeServer(name, handle)


def connect_ui_pipe(name: str, expected_server_pid: int, timeout: float = 10,
                    *, expected_server_sid: str = 'S-1-5-18') -> PipeChannel:
    import win32file
    import win32pipe
    import win32security
    if not name.startswith('\\\\.\\pipe\\classroom-chat-'):
        raise ValueError('invalid pipe name')
    win32pipe.WaitNamedPipe(name, int(timeout * 1000))
    handle = win32file.CreateFile(name, 0x80000000 | 0x40000000, 0, None, 3,
                                  0x40000000 | 0x00100000, None)  # anonymous SQOS
    channel = PipeChannel(handle)
    try:
        pid = win32pipe.GetNamedPipeServerProcessId(handle)
        descriptor = win32security.GetSecurityInfo(
            handle, win32security.SE_KERNEL_OBJECT, win32security.OWNER_SECURITY_INFORMATION)
        owner_sid = win32security.ConvertSidToStringSid(descriptor.GetSecurityDescriptorOwner())
        if pid != expected_server_pid or owner_sid != expected_server_sid:
            raise PermissionError('unexpected server process')
        return channel
    except Exception:
        channel.close()
        raise
