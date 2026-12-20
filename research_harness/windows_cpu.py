"""Windows APIs used only by the local server CPU controller."""
import ctypes as ct
from ctypes import wintypes as wt
import time

_DESKTOP = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
_BROWSERS = {"Chrome_WidgetWin_1", "MozillaWindowClass", "ApplicationFrameWindow"}


def _akasha_title(title):
    return any(title == label or title.startswith((label + " - ", label + " — "))
               for label in ("Akasha", "로그인 · Akasha", "Akasha · 소개로 이동"))


class WindowsHost:
    def __init__(self):
        k = self.kernel = ct.WinDLL("kernel32", use_last_error=True)
        k.GetCurrentProcess.restype = wt.HANDLE
        self.process = k.GetCurrentProcess()
        ptr = ct.POINTER(ct.c_size_t)
        k.GetProcessAffinityMask.argtypes = [wt.HANDLE, ptr, ptr]
        k.SetProcessAffinityMask.argtypes = [wt.HANDLE, ct.c_size_t]
        k.GetPriorityClass.argtypes = [wt.HANDLE]
        k.SetPriorityClass.argtypes = [wt.HANDLE, wt.DWORD]
        k.GetSystemTimes.argtypes = [ct.POINTER(ct.c_uint64)] * 3

    def masks(self):
        current, system = ct.c_size_t(), ct.c_size_t()
        if not self.kernel.GetProcessAffinityMask(self.process, ct.byref(current), ct.byref(system)):
            raise ct.WinError(ct.get_last_error())
        if not current.value & system.value:
            raise OSError("No single processor group available")
        return current.value, system.value

    def set_mask(self, mask):
        if not self.kernel.SetProcessAffinityMask(self.process, mask):
            raise ct.WinError(ct.get_last_error())

    def lower_priority(self):
        # Never raise an existing Idle or BelowNormal priority.
        if self.kernel.GetPriorityClass(self.process) == 0x20:
            if not self.kernel.SetPriorityClass(self.process, 0x4000):
                raise ct.WinError(ct.get_last_error())

    def times(self):
        idle, kernel, user = ct.c_uint64(), ct.c_uint64(), ct.c_uint64()
        if not self.kernel.GetSystemTimes(ct.byref(idle), ct.byref(kernel), ct.byref(user)):
            raise ct.WinError(ct.get_last_error())
        # Kernel time includes idle time. All three counters below are in 100 ns units.
        return idle.value, kernel.value + user.value, time.process_time_ns() // 100


class Desktop:
    """Observe only whether another app is in use. Do not retain window names or process lists."""
    def __init__(self):
        u = self.user = ct.WinDLL("user32", use_last_error=True)
        u.GetForegroundWindow.restype = wt.HWND
        u.GetClassNameW.argtypes = u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ct.c_int]
        u.IsIconic.argtypes = u.IsWindowVisible.argtypes = [wt.HWND]
        u.GetWindowLongW.argtypes = [wt.HWND, ct.c_int]
        self.cloak = ct.WinDLL("dwmapi").DwmGetWindowAttribute
        self.cloak.argtypes = [wt.HWND, wt.DWORD, ct.POINTER(wt.DWORD), wt.DWORD]
        self.callback = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        u.EnumWindows.argtypes = [self.callback, wt.LPARAM]

    def _allowed(self, hwnd):
        buf = ct.create_unicode_buffer(128)
        if not self.user.GetClassNameW(hwnd, buf, len(buf)):
            return False
        if buf.value in _DESKTOP:
            return True
        if buf.value in _BROWSERS:
            return bool(self.user.GetWindowTextW(hwnd, buf, len(buf))) and _akasha_title(buf.value)
        return False

    def quiet(self):
        u = self.user
        foreground = u.GetForegroundWindow()
        if not foreground or not self._allowed(foreground):
            return False

        @self.callback
        def visit(hwnd, _):
            try:
                if not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd) or hwnd == foreground:
                    return True
                if u.GetWindowLongW(hwnd, -20) & 0x80:  # WS_EX_TOOLWINDOW
                    return True
                cloaked = wt.DWORD()
                if self.cloak(hwnd, 14, ct.byref(cloaked), ct.sizeof(cloaked)) == 0 and cloaked.value:
                    return True
                return self._allowed(hwnd)
            except OSError:
                return False

        # A stopped enumeration (another visible app) or an API failure both mean "busy".
        return bool(u.EnumWindows(visit, 0))
