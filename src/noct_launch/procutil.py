"""子プロセスを起動するときの補助(作業フォルダと環境変数)。"""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path


def default_cwd(command: str) -> str | None:
    """cwd 未設定時の既定値。コマンドの実行ファイルがフルパスなら、その親フォルダ。"""
    # Windows のコマンドライン解釈(引用符など)に合わせて先頭の引数を取り出す
    argc = ctypes.c_int()
    shell32 = ctypes.windll.shell32
    shell32.CommandLineToArgvW.restype = ctypes.POINTER(ctypes.c_wchar_p)
    argv = shell32.CommandLineToArgvW(command, ctypes.byref(argc))
    if not argv:
        return None
    try:
        exe = argv[0] if argc.value else ""
    finally:
        ctypes.windll.kernel32.LocalFree(argv)
    path = Path(exe)
    if path.drive and path.is_absolute() and path.parent.is_dir():
        return str(path.parent)
    return None


def clean_env() -> dict[str, str]:
    """ランチャー自身の venv の影響を除いた環境変数を返す。

    `uv run` は VIRTUAL_ENV を設定し、PATH の先頭に venv の Scripts を足す。
    そのまま子に渡すと、子の python や uv がランチャーの venv を使おうとする。
    """
    env = dict(os.environ)  # Windows ではキーが大文字に揃う
    if sys.prefix == sys.base_prefix:  # venv の外で動いている
        return env

    def norm(p: str) -> str:
        return os.path.normcase(os.path.normpath(p))

    # 自分の venv を指しているときだけ消す
    if "VIRTUAL_ENV" in env and norm(env["VIRTUAL_ENV"]) == norm(sys.prefix):
        del env["VIRTUAL_ENV"]
    if "PATH" in env:
        scripts = norm(os.path.join(sys.prefix, "Scripts"))
        env["PATH"] = os.pathsep.join(
            p for p in env["PATH"].split(os.pathsep) if norm(p) != scripts
        )
    return env
