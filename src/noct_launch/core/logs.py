"""ログファイルの置き場所・一覧・掃除・改名・末尾の読み出しと、表示用のデコード。"""

from __future__ import annotations

import ctypes
import os
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

# ログの保存日数(これより古いログは削除する)
LOG_RETENTION_DAYS = 7

# ターミナル用のエスケープシーケンス(色指定などの CSI と、タイトル設定などの OSC)。
# ブラウザの <pre> では解釈されず ESC がゴミとして見えるので、表示時に取り除く。
_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\].*?(?:\x07|\x1b\\)")


def _decode_line(line: bytes) -> str:
    """ログ1行をデコードする。

    ログには UTF-8(自前のマーカーや Python の出力)と、cmd.exe などが出す
    OEM コードページ(日本語環境なら CP932)の行が混在する。UTF-8 として
    厳密に読めればそれを採用し、だめなら OEM コードページで読む。
    """
    try:
        return line.decode("utf-8")
    except UnicodeDecodeError:
        return line.decode(f"cp{ctypes.windll.kernel32.GetOEMCP()}", errors="replace")


def decode_output(data: bytes) -> str:
    """ログやコマンドの出力を、ブラウザに出せる文字列にする(行ごとのデコード + ANSI 除去)。"""
    text = "".join(_decode_line(ln) for ln in data.splitlines(keepends=True))
    return _ANSI_RE.sub("", text)


def write_marker(log: BinaryIO, text: str) -> None:
    """ランチャー自身が書く行(子の出力と区別できるよう ===== を付ける)を追記する。"""
    log.write(f"===== {text}\n".encode())
    log.flush()


class LogStore:
    """logs/ 以下の、項目ごとのログファイル。"""

    def __init__(self, log_dir: Path) -> None:
        self.dir = log_dir
        self.dir.mkdir(parents=True, exist_ok=True)

    def path(self, unit_id: str, stamp: str | None = None) -> Path:
        """ログファイルのパス。起動ごとに logs/<id>.<YYYY-MM-DD_HHMMSS>.log を作る。

        子がランチャーを介さずファイルへ直接書く(ランチャーが終了しても書き続け
        られるように)ため、実行中にファイルを切り替えることはできない。
        """
        return self.dir / f"{unit_id}.{stamp or time.strftime('%Y-%m-%d_%H%M%S')}.log"

    @contextmanager
    def open_run(
        self, unit_id: str, name: str, command: str, when: float | None = None
    ) -> Iterator[BinaryIO]:
        """新しいログファイルを開き、見出し行(操作名・日時・コマンド)を書いて渡す。

        name は "start" などの操作名、when はその日時(省略時は現在)。
        渡したファイルは、子の stdout / stderr にそのまま渡せる。
        """
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(when))
        with open(self.path(unit_id), "ab") as log:
            log.write(b"\n")
            write_marker(log, f"{name} {stamp}: {command}")
            yield log

    def files(self, unit_id: str) -> list[Path]:
        """古い順のログファイル一覧。日付なしの旧形式(<id>.log)は最も古い扱い。

        旧形式の日付別(<id>.YYYY-MM-DD.log)と起動ごと(<id>.YYYY-MM-DD_HHMMSS.log)は
        名前順がそのまま時系列になる(同じ日なら '.' < '_' で日付別が先)。
        """
        files = sorted(self.dir.glob(f"{unit_id}.????-??-??*.log"))
        legacy = self.dir / f"{unit_id}.log"
        return ([legacy] if legacy.exists() else []) + files

    def purge(self) -> None:
        """保存期間(LOG_RETENTION_DAYS)を過ぎたログを削除する。

        最終更新時刻で判定する。各ファイルの最後の書き込みが基準になり、
        削除済みプログラムのログも同じ基準で消える。実行中の子が開いているファイルは
        削除に失敗するので、そのまま残る。
        """
        limit = time.time() - LOG_RETENTION_DAYS * 86400
        for path in self.dir.glob("*.log"):
            try:
                if path.stat().st_mtime < limit:
                    path.unlink()
            except OSError:  # 他で開かれている等。次回の掃除で再試行する
                pass

    def rename(self, old: str, new: str) -> None:
        """ログファイルの名前を新しい id に付け替える。

        1つでも失敗したら(使用中など)元に戻して RuntimeError にする。ログが新旧の
        id に分かれて残ったり、書き込み中のファイルと食い違ったりしないように。
        """
        done: list[tuple[Path, Path]] = []
        try:
            for src in self.files(old):
                dst = src.with_name(new + src.name[len(old) :])
                src.rename(dst)
                done.append((src, dst))
        except OSError as e:
            for src, dst in reversed(done):
                try:
                    dst.rename(src)
                except OSError:
                    pass
            raise RuntimeError(
                f"ログファイルの名前を変更できませんでした({e.strerror or e})。"
                "実行中の場合は、停止してから、もう一度保存してください"
            ) from e

    def read_tail(self, unit_id: str, max_bytes: int) -> str:
        """最新のファイルから遡って、max_bytes に達するまで連結した末尾を返す。"""
        data = b""
        cut = False
        for path in reversed(self.files(unit_id)):
            remaining = max_bytes - len(data)
            try:
                with open(path, "rb") as f:
                    size = os.fstat(f.fileno()).st_size
                    if size >= remaining:
                        f.seek(size - remaining)
                        cut = True
                    data = f.read() + data
            except OSError:  # 読み出し中に purge で消えた等
                continue
            if cut:
                break
        if cut:
            # 先頭は途中で切れた行(マルチバイト文字の途中かもしれない)なので捨てる
            data = data.partition(b"\n")[2]
        return decode_output(data)
