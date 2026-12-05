"""利用者の操作の記録(data/operations.log)。

項目の追加・編集・削除と、起動・停止・再起動・ターミナルを開く操作を1行ずつ残す。
エクスプローラーを開く・URL を開く操作は記録しない。
標準ライブラリの RotatingFileHandler で、サイズが上限を超えたら世代を送る。
コマンドの中身は書かない(パスワードなどを含みうるため)。
接続元(IP:ポート・接続元プロセス・UA)を添える。
"""

from __future__ import annotations

import itertools
import logging
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

import psutil

# 1行は100バイト程度なので、1MB × 4世代でも数万件分になる。
# 設定項目にはしない(利用者が調整する必要のある量ではないため)
MAX_BYTES = 1024 * 1024
BACKUP_COUNT = 3

_counter = itertools.count()


def _one_line(text: object) -> str:
    """改行を含むメッセージでも1行に収める(1操作1行を保つ)。"""
    return " ".join(str(text).split())


UA_MAX = 200


def _client_process(ip: str, port: int) -> str:
    """接続元のポートを持つプロセスを「pid=1234 proc=chrome.exe」の形で返す。

    ローカルの接続は、クライアント側の端点(ローカルアドレス=接続元の ip:port)を
    持つプロセスが接続元。接続がすでに閉じた・権限がないなどで分からなければ「pid=?」。
    """
    try:
        for c in psutil.net_connections(kind="tcp"):
            if c.pid and c.laddr and c.laddr.port == port and c.laddr.ip == ip:
                try:
                    return f"pid={c.pid} proc={psutil.Process(c.pid).name()}"
                except psutil.Error:
                    return f"pid={c.pid} proc=?"
    except (psutil.Error, OSError):
        pass
    return "pid=?"


def describe_client(host: str | None, port: int | None, user_agent: str | None) -> str:
    """操作の記録に添える接続元の情報(IP:ポート・接続元プロセス・UA)。

    UA はクライアントの自己申告なので偽装できる(ブラウザか curl などかの区別の目安)。
    接続元プロセスはポートから引くので偽装しにくい。トークンは全員共通で、
    利用者の区別には使えない。
    """
    if host is None or port is None:
        return "client=?"
    ua = _one_line(user_agent or "-")[:UA_MAX].replace('"', "'")
    return f'client={host}:{port} {_client_process(host, port)} ua="{ua}"'


class AuditLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        # グローバルな logging の設定(uvicorn など)と混ざらないよう、専用の
        # ロガーに専用のハンドラを付ける。名前は Manager を作り直しても被らないよう連番にする
        self._logger = logging.getLogger(f"noct_launch.audit.{next(_counter)}")
        self._logger.propagate = False
        self._logger.setLevel(logging.INFO)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                path, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8"
            )
        except OSError:  # 記録できなくても、ランチャーの操作は止めない
            return
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S")
        )
        self._logger.addHandler(handler)

    def record(
        self,
        action: str,
        pid: str,
        result: str,
        detail: object = "",
        client: str = "",
    ) -> None:
        """1行追記する。result は "ok" か "error"。client は describe_client の結果。

        失敗しても例外は出さない。
        """
        line = f"{action} {_one_line(pid)} {result}"
        if detail:
            line += f" {_one_line(detail)}"
        if client:
            line += f" {client}"
        self.write(line)

    def write(self, line: str) -> None:
        """日時を付けて1行追記する(呼び出し側で1行にしておくこと)。"""
        self._logger.info(line)

    def close(self) -> None:
        for h in list(self._logger.handlers):
            h.close()
            self._logger.removeHandler(h)


# 同じ接続元・同じ理由の拒否を、この秒数に1行へまとめる
DENIED_WINDOW = 60.0
_DENIED_MAX_KEYS = 1000
_VALUE_MAX = 200


def _clip(value: object) -> str:
    """攻撃者が決められる値(パス・Host・Origin など)を、1行・短く・引用符なしにする。"""
    return _one_line(value or "-")[:_VALUE_MAX].replace('"', "'")


class DeniedLog:
    """不正なアクセスとして弾いたリクエストの記録(data/denied.log)。操作の記録とは別ファイル。

    トークンを書かないよう、URL はクエリを除いたパスだけを受け取る。
    ブラウザの古いタブがランチャーの再起動後も2秒ごとに 401 を起こすので、
    同じ(理由, 接続元 IP, UA)は DENIED_WINDOW 秒に1行へまとめ、
    間に省いた回数は次の行に suppressed=N で添える。
    """

    def __init__(self, path: Path, window: float | None = None) -> None:
        self._log = AuditLog(path)
        self._window = DENIED_WINDOW if window is None else window
        self._lock = threading.Lock()
        # key -> [最後に書いた時刻, 省いた回数]
        self._seen: dict[tuple, list[float]] = {}

    def record(
        self,
        reason: str,
        method: str,
        path: str,
        host: str | None,
        port: int | None,
        user_agent: str | None,
        headers: dict[str, str | None],
    ) -> None:
        """headers は記録したいヘッダ(Host・Origin など)の名前と値。失敗しても例外は出さない。"""
        key = (reason, host, user_agent)
        now = time.monotonic()
        with self._lock:
            entry = self._seen.get(key)
            if entry and now - entry[0] < self._window:
                entry[1] += 1
                return
            suppressed = int(entry[1]) if entry else 0
            if len(self._seen) >= _DENIED_MAX_KEYS:  # 攻撃でも際限なく増やさない
                self._seen = {
                    k: v for k, v in self._seen.items() if now - v[0] < self._window
                }
            self._seen[key] = [now, 0]
        # プロセスの特定(重い)は、行を書くときだけ。ロックの外で行う
        parts = [reason, _clip(method), _clip(path)]
        parts.append(describe_client(host, port, user_agent))
        parts += [f'{k}="{_clip(v)}"' for k, v in headers.items()]
        if suppressed:
            parts.append(f"suppressed={suppressed}")
        self._log.write(" ".join(parts))

    def close(self) -> None:
        self._log.close()
