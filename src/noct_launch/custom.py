"""カスタム型の項目(仮想環境など)の実行補助: コマンドの実行、状態、統計の解釈。

取り決め(状態コマンドの終了コード、統計コマンドの出力形式)は
docs/custom-commands.md に書いてある。変えるときはドキュメントも直すこと。
"""

from __future__ import annotations

import collections
import json
import logging
import math
import re
import subprocess
import threading
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import psutil

DETAIL_MAX = 80  # 一覧に出す、状態コマンドの出力1行目の最大文字数
HISTORY_LEN = 60

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Settings:
    """アプリ全体の設定(settings.toml の [custom])。値はすべて秒。

    取り決めは docs/settings.md に書いてある。変えるときはドキュメントも直すこと。
    """

    # 起動・停止・再起動のコマンドのタイムアウト。UAC の承認待ちも含む
    op_timeout: float = 180.0
    # 状態・統計・ログのコマンドのタイムアウト
    check_timeout: float = 10.0
    # 状態・統計を取得する間隔。PowerShell や wsl.exe は起動が重い
    check_interval: float = 5.0
    # 起動・停止コマンドが終わったあと、状態が目的の状態になるまで「起動中」
    # 「停止中」と表示し続ける上限。VM は ps1 が終わってから ssh が通るまでに時間がかかる。
    # 統計のモニタを自動で切り替えるときの「一定時間」にも使う(CustomState の monitor 参照)
    transition_timeout: float = 60.0


def _positive(v: object) -> float | None:
    """設定値として使える数(真偽値でなく、有限で、0 より大きい)なら float、だめなら None。"""
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    return float(v) if math.isfinite(v) and v > 0 else None


def settings_template() -> str:
    """自動生成する settings.toml の中身。全部コメントアウトした既定値(読んでも既定のまま)。"""
    d = Settings()
    return f"""\
# noct-launch の設定。形式と各キーの意味は docs/settings.md を参照。
# このファイルはランチャーの起動時に1回だけ読みます。変えたら再起動してください。
# 変えたいキーの行頭の # を外して、値を書き換えます(値はすべて秒)。

[custom]
# 起動・停止・再起動コマンドのタイムアウト(UAC の承認待ちを含む)
# op_timeout = {d.op_timeout:g}
# 状態・統計・ログコマンドのタイムアウト
# check_timeout = {d.check_timeout:g}
# 状態・統計を取得する間隔
# check_interval = {d.check_interval:g}
# 操作の直後に「起動中」「停止中」と表示し続ける上限(統計のモニタの自動切り替えの時間にも使う)
# transition_timeout = {d.transition_timeout:g}
"""


def ensure_settings_file(path: Path) -> None:
    """settings.toml がなければ、既定値をコメントで書いた雛形を作る。

    あるファイル(空でも)には触れない。作れなくても起動は止めない。
    """
    try:
        with path.open("x", encoding="utf-8", newline="\n") as f:
            f.write(settings_template())
    except FileExistsError:
        pass
    except OSError as e:
        log.warning("%s を作れませんでした(なくても動きます): %s", path, e)


def load_settings(path: Path) -> Settings:
    """settings.toml を読む。ファイルがなければ既定値。

    起動を止めないため、読めない・不正な値は警告を出して既定値で続行する
    (トレイ版では stderr が tray.log に向く)。
    """
    defaults = Settings()
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return defaults
    except OSError as e:
        log.warning("%s を読めないため、既定の設定を使います: %s", path, e)
        return defaults
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        log.warning("%s を解釈できないため、既定の設定を使います: %s", path, e)
        return defaults

    for key in data.keys() - {"custom"}:
        log.warning("%s: 未知のセクション [%s] は無視します", path, key)
    section = data.get("custom", {})
    if not isinstance(section, dict):
        log.warning("%s: custom はテーブル([custom])にしてください", path)
        return defaults
    values: dict[str, float] = {}
    for key, v in section.items():
        if key not in defaults.__dataclass_fields__:
            log.warning("%s: 未知のキー custom.%s は無視します", path, key)
        elif (n := _positive(v)) is None:
            log.warning(
                "%s: custom.%s は 0 より大きい数にしてください(%r)。既定値 %s を使います",
                path,
                key,
                v,
                getattr(defaults, key),
            )
        else:
            values[key] = n
    return Settings(**values)


@dataclass
class CustomState:
    """カスタム型の項目1つ分の実行時の状態(保存しない)。"""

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
    # ---- 統計のモニタ(統計コマンドを定期実行するか。保存しない。docs/custom-commands.md) ----
    monitor: bool = False
    # 統計が取れない状態が続き始めた時刻(monotonic)。取れたら None に戻す
    fail_since: float | None = None
    # この時刻までは、モニタが無効でも統計を試し、取れたら有効にする(起動・再起動の直後)
    arm_until: float = 0.0
    # この時刻までに「実行中」を確認したら、モニタを有効にする(ランチャーの起動直後)
    startup_until: float = 0.0
    # 停止の操作のあと。統計が取れなくなったら、待たずにモニタを無効にする
    stop_pending: bool = False
    # 同じコマンドを重ねて起動しないための実行中フラグ("status" / "stats" / "log")
    busy: set[str] = field(default_factory=set)
    last_log: str = ""  # ログコマンドの直近の出力(実行中に読まれたら代わりに返す)
    lock: threading.Lock = field(default_factory=threading.Lock)


def kill_tree(pid: int) -> None:
    try:
        root = psutil.Process(pid)
        procs = [root, *root.children(recursive=True)]
    except psutil.Error:
        return
    for p in procs:
        try:
            p.kill()
        except psutil.Error:
            pass


def run_capture(
    command: str,
    env: dict[str, str],
    cwd: str | None,
    timeout: float,
    *,
    merge_stderr: bool = False,
) -> tuple[int | None, bytes]:
    """コマンドを実行して (終了コード, 標準出力) を返す。

    起動できなかったときやタイムアウトしたときの終了コードは None。
    タイムアウトしたらツリーごと強制終了する(固まったコマンドが溜まらないように)。
    """
    try:
        proc = subprocess.Popen(
            command,  # 1つの文字列のまま渡す(シェルは使わない)
            cwd=cwd,
            env=env,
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


_UNITS = {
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
        n = float(m[1]) * _UNITS[(m[2] or "").lower()]
        return int(n) if math.isfinite(n) else None
    n = _number(v)
    return None if n is None else int(n)


def parse_stats(text: str) -> tuple[float | None, int | None]:
    """統計コマンドの出力(1行目の JSON)を (CPU%, メモリのバイト数) にする。"""
    line = _first(text) if len(text) < 65536 else ""
    try:
        d = json.loads(line)
    except ValueError:
        return None, None
    if not isinstance(d, dict):
        return None, None
    return parse_cpu(d.get("cpu")), parse_mem(d.get("mem"))
