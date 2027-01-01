from contextlib import contextmanager


@contextmanager
def operation_lock():
    import win32api
    import win32event
    handle = win32event.CreateMutex(None, False, 'Global\\ClassroomControlServerMaintenance')
    acquired = False
    try:
        acquired = win32event.WaitForSingleObject(handle, 0) in (win32event.WAIT_OBJECT_0, 0x80)
        if not acquired:
            raise RuntimeError('另一项安装、更新或服务管理操作正在进行，请稍后重试。')
        yield
    finally:
        if acquired:
            win32event.ReleaseMutex(handle)
        win32api.CloseHandle(handle)
