"""起動したウィンドウを前面に出す。

バックグラウンドのプロセス(このサーバー)が起動したウィンドウは、Windows の
フォアグラウンド制限で裏に回ることがある。起動前に許可を出すだけでは安定しないので、
起動後に新しいウィンドウを探し、AttachThreadInput を使って自分で前面に出す。
"""

from __future__ import annotations

import ctypes
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [_ENUMPROC, wintypes.LPARAM]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [
    wintypes.HWND,
    ctypes.POINTER(wintypes.DWORD),
]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetForegroundWindow.restype = wintypes.HWND
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.BringWindowToTop.argtypes = [wintypes.HWND]
kernel32.GetCurrentThreadId.restype = wintypes.DWORD

SW_RESTORE = 9

# 開いたあと前面に出すウィンドウのクラス名
EXPLORER_CLASSES = {"CabinetWClass"}
TERMINAL_CLASSES = {"CASCADIA_HOSTING_WINDOW_CLASS", "ConsoleWindowClass"}


def _windows(classes: set[str]) -> dict[int, str]:
    """可視のトップレベルウィンドウのうち、クラス名が classes のもの {hwnd: タイトル}。"""
    found: dict[int, str] = {}

    @_ENUMPROC
    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, buf, 256)
            if buf.value in classes:
                title = ctypes.create_unicode_buffer(512)
                user32.GetWindowTextW(hwnd, title, 512)
                found[hwnd] = title.value
        return True

    user32.EnumWindows(cb, 0)
    return found


def snapshot(classes: set[str]) -> set[int]:
    return set(_windows(classes))


def bring_to_front(hwnd: int) -> None:
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    # 現在の前面ウィンドウのスレッドに入力を接続すると SetForegroundWindow が通る
    fg = user32.GetForegroundWindow()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    me = kernel32.GetCurrentThreadId()
    attached = (
        bool(fg_tid) and fg_tid != me and user32.AttachThreadInput(me, fg_tid, True)
    )
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(me, fg_tid, False)


def front_new_window(
    classes: set[str], before: set[int], title: str | None = None, timeout: float = 4.0
) -> None:
    """起動後に現れた新しいウィンドウを前面に出す(別スレッドで待つ)。

    新しいウィンドウが無くても、title と一致する既存のウィンドウがあればそれを前面に出す
    (エクスプローラは開いているフォルダなら新規ウィンドウを作らないため)。
    """

    def run():
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            now = _windows(classes)
            new = [h for h in now if h not in before]
            if new:
                bring_to_front(new[0])
                return
            if title is not None:
                same = [h for h, t in now.items() if t == title]
                if same:
                    bring_to_front(same[0])
                    return
            time.sleep(0.1)

    threading.Thread(target=run, daemon=True).start()


@contextmanager
def front_launched(classes: set[str], title: str | None = None) -> Iterator[None]:
    """with の中で開いたウィンドウを、抜けたあとに前面に出す(front_new_window)。

    中で例外になった(開けなかった)ときは何もしない。
    """
    before = snapshot(classes)
    yield
    front_new_window(classes, before, title=title)
