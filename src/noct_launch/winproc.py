"""Windows のプロセス操作(再接続したプロセスの待機と、別コンソールへの CTRL_BREAK)。

このファイルは補助プロセスとしてスクリプト実行もされる(send_ctrl_break 参照)。
そのため標準ライブラリ以外を import しないこと。
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
from ctypes import wintypes

_SYNCHRONIZE = 0x00100000
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 0x102
_INFINITE = 0xFFFFFFFF
_CTRL_BREAK_EVENT = 1

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.WaitForSingleObject.restype = wintypes.DWORD
_k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.AttachConsole.argtypes = [wintypes.DWORD]
_k32.GenerateConsoleCtrlEvent.argtypes = [wintypes.DWORD, wintypes.DWORD]
_k32.SetConsoleCtrlHandler.argtypes = [ctypes.c_void_p, wintypes.BOOL]


class AttachedProcess:
    """ランチャーの前回の起動で立ち上げたプロセスを、Popen と同じ形(pid / poll / wait)で扱う。

    ハンドルを開いたままにしておくことで、終了後も PID が別のプロセスに
    使い回されず、終了コードも後から取れる。
    """

    def __init__(self, pid: int, handle: int) -> None:
        self.pid = pid
        self._h = handle
        self.returncode: int | None = None

    @classmethod
    def open(cls, pid: int) -> AttachedProcess | None:
        h = _k32.OpenProcess(
            _SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION, False, pid
        )
        return cls(pid, h) if h else None

    def _wait_ms(self, ms: int) -> int | None:
        if self.returncode is not None:
            return self.returncode
        if _k32.WaitForSingleObject(self._h, ms) != _WAIT_OBJECT_0:
            return None
        code = wintypes.DWORD()
        if _k32.GetExitCodeProcess(self._h, ctypes.byref(code)):
            self.returncode = code.value
        return self.returncode

    def poll(self) -> int | None:
        return self._wait_ms(0)

    def wait(self, timeout: float | None = None) -> int | None:
        ms = _INFINITE if timeout is None else max(0, int(timeout * 1000))
        code = self._wait_ms(ms)
        if code is None:
            raise subprocess.TimeoutExpired(cmd=str(self.pid), timeout=timeout or 0)
        return code

    def close(self) -> None:
        if self._h:
            _k32.CloseHandle(self._h)
            self._h = None

    def __del__(self) -> None:
        self.close()


def send_ctrl_break(pid: int, timeout: float = 5.0) -> bool:
    """別コンソールで動くプロセスグループ pid に CTRL_BREAK を送る。

    相手のコンソールに接続(AttachConsole)するにはこちらのコンソールを
    手放す必要があり、ランチャー自身で行うと起動元のターミナルから外れてしまう。
    そのため、このファイルを補助プロセスとして実行して送らせる。
    """
    try:
        r = subprocess.run(
            # -I: スクリプトのフォルダ(パッケージ内)を sys.path に入れない
            [sys.executable, "-I", __file__, str(pid)],
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def _ctrl_break_main(pid: int) -> int:
    _k32.FreeConsole()
    if not _k32.AttachConsole(pid):
        return 1
    # 念のため自分は無視する(相手のグループ宛てなので本来は届かない)
    _k32.SetConsoleCtrlHandler(None, True)
    ok = _k32.GenerateConsoleCtrlEvent(_CTRL_BREAK_EVENT, pid)
    _k32.FreeConsole()
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(_ctrl_break_main(int(sys.argv[1])))
