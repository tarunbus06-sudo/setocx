"""One SETOCX at a time: a Windows named lock for the engine and for history downloads, and helpers to reuse the open
Edge window."""

import ctypes, os, time
from ctypes import wintypes as w

_held = {}


def acquire(name):
    """True if this process now owns the named lock. Windows releases it when the process ends, even after a crash."""
    if os.name != "nt" or name in _held:
        return True
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype = w.HANDLE
    k.CreateMutexW.argtypes = [ctypes.c_void_p, w.BOOL, w.LPCWSTR]
    k.CloseHandle.argtypes = [w.HANDLE]
    h = k.CreateMutexW(None, False, "Local\\SETOCX-" + name)
    if not h:
        return True
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        k.CloseHandle(h)
        return False
    _held[name] = h
    return True


def release(name):
    h = _held.pop(name, None)
    if h:
        k = ctypes.WinDLL("kernel32")
        k.CloseHandle.argtypes = [w.HANDLE]
        k.CloseHandle(h)


def is_dashboard(title, exe):
    """The dashboard's own Edge window: page title 'SETOCX' or 'SETOCX <dot> Page'. A normal Edge tab ends in '... Edge'
    and is left alone."""
    return (
        exe.lower() == "msedge.exe"
        and (title == "SETOCX" or title.startswith("SETOCX \u00b7 "))
        and not title.endswith("Edge")
    )


def _exe(u, k, h):
    pid = w.DWORD()
    u.GetWindowThreadProcessId(h, ctypes.byref(pid))
    p = k.OpenProcess(0x1000, False, pid.value)
    if not p:
        return ""
    b = ctypes.create_unicode_buffer(1024)
    n = w.DWORD(1024)
    ok = k.QueryFullProcessImageNameW(p, 0, b, ctypes.byref(n))
    k.CloseHandle(p)
    return os.path.basename(b.value) if ok else ""


def windows():
    """Handles of open dashboard windows."""
    if os.name != "nt":
        return []
    u, k = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    out = []
    k.OpenProcess.restype = w.HANDLE
    k.CloseHandle.argtypes = [w.HANDLE]
    k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    u.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
    u.IsWindowVisible.argtypes = [w.HWND]
    u.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
    proto = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

    def each(h, _):
        if u.IsWindowVisible(h):
            b = ctypes.create_unicode_buffer(512)
            u.GetWindowTextW(h, b, 512)
            if b.value.startswith("SETOCX") and is_dashboard(b.value, _exe(u, k, h)):
                out.append(h)
        return True

    cb = proto(each)
    u.EnumWindows.argtypes = [proto, w.LPARAM]
    u.EnumWindows(cb, 0)
    return out


def focus(h):
    """Bring one window to the front, restoring it if minimised."""
    u = ctypes.WinDLL("user32")
    for f in (u.IsIconic, u.SetForegroundWindow):
        f.argtypes = [w.HWND]
    u.ShowWindow.argtypes = [w.HWND, ctypes.c_int]
    if u.IsIconic(h):
        u.ShowWindow(h, 9)
    u.keybd_event(0x12, 0, 0, 0)
    u.keybd_event(0x12, 0, 2, 0)  # Windows only lets a program change focus after a key event
    return bool(u.SetForegroundWindow(h))


def close(h):
    u = ctypes.WinDLL("user32")
    u.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    u.PostMessageW(h, 0x10, 0, 0)


def keep_one():
    """Focus the open dashboard window and close extra ones. False if none is open."""
    hs = windows()
    for h in hs[1:]:
        close(h)
    if hs:
        focus(hs[0])
    return bool(hs)


def close_all():
    """Close windows left over from an earlier run (they show a dead page)."""
    for h in windows():
        close(h)
    for _ in range(20):
        if not windows():
            return
        time.sleep(0.1)
