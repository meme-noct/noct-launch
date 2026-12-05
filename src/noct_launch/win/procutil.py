"""子プロセスの補助(コマンドの起動、作業フォルダと環境変数、プロセスツリーの取得と強制終了)。"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path

import psutil


def popen_command(
    command: str, *, cwd: str = "", env: dict[str, str] | None = None, **kw
) -> subprocess.Popen:
    """利用者が設定したコマンド文字列を子プロセスとして起動する。

    command は1つの文字列のまま渡す(Windows のコマンドライン解釈に従い、シェルは
    使わない)。作業フォルダは cwd(空なら default_cwd)、環境変数は既定で clean_env()。
    残りの引数(標準入出力、creationflags など)はそのまま Popen に渡す。
    """
    return subprocess.Popen(
        command,
        cwd=cwd or default_cwd(command),
        env=clean_env() if env is None else env,
        **kw,
    )


def tree(root_pid: int) -> list[psutil.Process]:
    """root_pid とその子孫のプロセス。root がもう無ければ空。"""
    try:
        root = psutil.Process(root_pid)
        return [root, *root.children(recursive=True)]
    except psutil.Error:
        return []


def kill_all(procs: list[psutil.Process]) -> None:
    """procs を強制終了する。既に終了したものは無視する。"""
    for p in procs:
        try:
            p.kill()
        except psutil.Error:
            pass


def kill_tree(pid: int) -> None:
    kill_all(tree(pid))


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
