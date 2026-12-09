"""Foreground observation for the background-operation tests.

A sentinel window stands in for the user's app: the tests put it in front, run ok-use against covered
target windows, and check that no target window (or a popup it owns, or any window of a target process)
became the foreground window at any moment.
"""
import ctypes
from ctypes import wintypes as wt
import threading
import time

from ok_use import win32 as w

GA_ROOTOWNER = 3


def root_owner(hwnd: int) -> int:
    return int(w.user32.GetAncestor(hwnd, GA_ROOTOWNER) or hwnd or 0)


class ForegroundEvents:
    """Samples GetForegroundWindow every millisecond and records EVENT_SYSTEM_FOREGROUND events.

    Chromium emits synthetic foreground accessibility events when DOM focus moves, while the real foreground
    window stays put, so each event records the actual foreground window at callback time."""

    def __init__(self):
        self.events = []    # (time, event hwnd, real foreground)
        self.samples = []   # (time, real foreground), only when it changes
        self.ready = threading.Event()
        self.stop_poll = threading.Event()
        self.thread = threading.Thread(target=self._hook, daemon=True)
        self.poller = threading.Thread(target=self._poll, daemon=True)
        self.tid = 0

    def _poll(self):
        last = None
        while not self.stop_poll.wait(.001):
            now = w.foreground_window()
            if now != last:
                self.samples.append((time.perf_counter(), now))
                last = now

    def _hook(self):
        u = ctypes.WinDLL('user32', use_last_error=True)
        callback_type = ctypes.WINFUNCTYPE(None, wt.HANDLE, wt.DWORD, wt.HWND, wt.LONG, wt.LONG, wt.DWORD, wt.DWORD)

        @callback_type
        def callback(hook, event, hwnd, object_id, child_id, tid, timestamp):
            self.events.append((time.perf_counter(), int(hwnd or 0), w.foreground_window()))

        u.SetWinEventHook.restype = wt.HANDLE
        u.SetWinEventHook.argtypes = [wt.DWORD, wt.DWORD, wt.HMODULE, callback_type, wt.DWORD, wt.DWORD, wt.DWORD]
        u.UnhookWinEvent.argtypes = [wt.HANDLE]
        self.tid = ctypes.windll.kernel32.GetCurrentThreadId()
        hook = u.SetWinEventHook(3, 3, None, callback, 0, 0, 0)  # EVENT_SYSTEM_FOREGROUND, out of context
        assert hook, 'could not install the foreground event observer'
        msg = wt.MSG()
        u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        self.ready.set()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u.DispatchMessageW(ctypes.byref(msg))
        u.UnhookWinEvent(hook)

    def __enter__(self):
        self.thread.start()
        assert self.ready.wait(5)
        self.poller.start()
        return self

    def __exit__(self, *exc):
        ctypes.windll.user32.PostThreadMessageW(self.tid, 0x12, 0, 0)  # WM_QUIT
        self.thread.join(5)
        self.stop_poll.set()
        self.poller.join(5)

    def foregrounds_since(self, t0: float) -> list[int]:
        """Every window that was really in front at some moment after t0."""
        found = [h for t, h in self.samples if t >= t0] + [fg for t, _h, fg in self.events if t >= t0]
        before = [h for t, h in self.samples if t < t0]
        if before:
            found.insert(0, before[-1])
        return found


class Sentinel:
    """A small window of the test's own that plays the user's foreground app."""

    TITLE = 'ok-use background test sentinel'

    def __init__(self):
        self.hwnd = 0
        self._ready = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()
        assert self._ready.wait(10), 'sentinel window did not start'

    @classmethod
    def create(cls, external: bool):
        return ExternalSentinel() if external else cls()

    def _run(self):
        import tkinter as tk
        root = tk.Tk()
        root.title(self.TITLE)
        root.geometry('360x90+20+20')
        tk.Label(root, text='ok-use background test: this window must stay in front').pack()
        entry = tk.Entry(root)
        entry.pack(fill='x')
        entry.focus_set()
        root.update()
        self.hwnd = int(root.wm_frame(), 16)
        self._ready.set()
        root.mainloop()

    def take_foreground(self) -> bool:
        for _ in range(20):
            if w.foreground_window() == self.hwnd:
                return True
            w.focus_window(self.hwnd)
            time.sleep(.1)
        return w.foreground_window() == self.hwnd


class ExternalSentinel(Sentinel):
    """The same window in a process of its own: the usual case, where the user's app is not ok-use's process.
    The in-process sentinel is the strict case: Windows then lets providers take the foreground more easily."""

    SCRIPT = ('import tkinter as tk\nr = tk.Tk(); r.title(%r); r.geometry("360x90+20+20")\n'
              'tk.Label(r, text="ok-use background test: this window must stay in front").pack()\n'
              'e = tk.Entry(r); e.pack(fill="x"); e.focus_set(); r.mainloop()\n')

    def __init__(self):
        import atexit
        import subprocess
        import sys
        self.proc = subprocess.Popen([sys.executable, '-c', self.SCRIPT % self.TITLE], stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        atexit.register(self.proc.kill)
        self.hwnd = 0
        for _ in range(100):
            found = [h for h in w.enum_windows() if w.window_text(h) == self.TITLE]  # the venv launcher starts a child
            if found:
                self.hwnd = found[0]
                break
            time.sleep(.1)
        assert self.hwnd, 'external sentinel window did not start'


class StepFailed(AssertionError):
    pass


class Unsupported(Exception):
    pass


class Target:
    """The windows and processes that must never come to the front."""

    def __init__(self, hwnds=(), pids=()):
        self.hwnds, self.pids = set(hwnds), set(pids)

    def owns(self, hwnd: int) -> bool:
        if not hwnd:
            return False
        if hwnd in self.hwnds or root_owner(hwnd) in self.hwnds:
            return True
        return bool(self.pids) and w.window_pid(hwnd)[0] in self.pids
