"""カスタム型のユニット(仮想環境など)の実行補助: コマンドの実行、実行時の状態、メトリクスの解釈。

取り決め(状態コマンドの終了コード、メトリクスコマンドの出力形式)は
docs/custom-commands.md に書いてある。変えるときはドキュメントも直すこと。
"""

from __future__ import annotations

import collections
import json
import math
import re
import subprocess
import threading
from dataclasses import dataclass, field

from ..core.models import HISTORY_LEN
from ..win.procutil import kill_tree, popen_command

DETAIL_MAX = 80  # 一覧に出す、状態コマンドの出力1行目の最大文字数


@dataclass
class CustomState:
    """カスタム型のユニット1つ分の実行時の状態(保存しない)。"""

    # 実行中の操作("start" / "stop" / "restart")。None なら操作を受け付ける
    op: str | None = None
    # 操作後の待ち: (目的の状態 "running" / "stopped", 期限の monotonic 時刻)
    waiting: tuple[str, float] | None = None
    # 最後に取得した状態("running" / "stopped" / "unknown")。未取得なら None
    state: str | None = None
    detail: str = ""
    error: str = ""  # 最後の操作の失敗内容。次の操作で消える
    cpu: collections.deque = field(
        default_factory=lambda: collections.deque(maxlen=HISTORY_LEN)
    )
    mem: collections.deque = field(
        default_factory=lambda: collections.deque(maxlen=HISTORY_LEN)
    )
    # ---- メトリクスのモニタ(メトリクスコマンドを定期実行するか。保存しない。docs/custom-commands.md) ----
    monitor: bool = False
    # メトリクスが取れない状態が続き始めた時刻(monotonic)。取れたら None に戻す
    fail_since: float | None = None
    # この時刻までは、モニタが無効でもメトリクスを試し、取れたら有効にする(起動・再起動の直後)
    arm_until: float = 0.0
    # この時刻までに「実行中」を確認したら、モニタを有効にする(ランチャーの起動直後)
    startup_until: float = 0.0
    # 停止の操作のあと。メトリクスが取れなくなったら、待たずにモニタを無効にする
    stop_pending: bool = False
    # 同じコマンドを重ねて起動しないための実行中フラグ("status" / "metrics" / "log")
    busy: set[str] = field(default_factory=set)
    last_log: str = ""  # ログコマンドの直近の出力(実行中に読まれたら代わりに返す)
    lock: threading.Lock = field(default_factory=threading.Lock)


def run_capture(
    command: str, timeout: float, *, merge_stderr: bool = False
) -> tuple[int | None, bytes]:
    """コマンドを実行して (終了コード, 標準出力) を返す。

    起動できなかったときやタイムアウトしたときの終了コードは None。
    タイムアウトしたらツリーごと強制終了する(固まったコマンドが溜まらないように)。
    """
    try:
        proc = popen_command(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if merge_stderr else subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except OSError as e:
        return None, str(e).encode()
    try:
        out, _ = proc.communicate(timeout=timeout)
        return proc.returncode, out
    except subprocess.TimeoutExpired:
        kill_tree(proc.pid)
        try:
            out, _ = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:  # 孫がパイプを掴んだまま残った
            out = b""
        return None, out


def _first(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""


def first_line(text: str) -> str:
    """一覧に出す詳しい状態(空でない最初の行。長ければ切る)。"""
    return _first(text)[:DETAIL_MAX]


_SIZE_FACTORS = {
    "": 1,
    "b": 1,
    "kb": 1000,
    "mb": 1000**2,
    "gb": 1000**3,
    "tb": 1000**4,
    "kib": 1024,
    "mib": 1024**2,
    "gib": 1024**3,
    "tib": 1024**4,
}
_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kmgt]?i?b)?\s*$", re.IGNORECASE)


def _number(v: object) -> float | None:
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    return float(v) if math.isfinite(v) and v >= 0 else None


def parse_cpu(v: object) -> float | None:
    """CPU 使用率(%)。数値か "12.3%" のような文字列。"""
    if isinstance(v, str):
        try:
            return _number(float(v.strip().removesuffix("%")))
        except ValueError:
            return None
    return _number(v)


def parse_mem(v: object) -> int | None:
    """メモリ(バイト)。数値か "100MiB" のような単位付き文字列。

    docker stats の "100MiB / 7.6GiB"(使用量 / 上限)をそのまま流せるよう、
    "/" より後ろは無視する。
    """
    if isinstance(v, str):
        m = _SIZE_RE.match(v.split("/", 1)[0])
        if not m:
            return None
        n = float(m[1]) * _SIZE_FACTORS[(m[2] or "").lower()]
        return int(n) if math.isfinite(n) else None
    n = _number(v)
    return None if n is None else int(n)


def parse_metrics(text: str) -> tuple[float | None, int | None]:
    """メトリクスコマンドの出力(1行目の JSON)を (CPU%, メモリのバイト数) にする。"""
    line = _first(text) if len(text) < 65536 else ""
    try:
        d = json.loads(line)
    except ValueError:
        return None, None
    if not isinstance(d, dict):
        return None, None
    return parse_cpu(d.get("cpu")), parse_mem(d.get("mem"))
