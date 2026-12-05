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
        self._logger.info(line)

    def close(self) -> None:
        for h in list(self._logger.handlers):
            h.close()
            self._logger.removeHandler(h)
