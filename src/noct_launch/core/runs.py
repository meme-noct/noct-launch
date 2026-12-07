"""実行情報(runs.json)の読み書きと、保存したプロセスが本人かどうかの照合。

実行中の CLI 型ユニットの PID・作成時刻・起動時刻を保存しておき、ランチャーを起動し直した
ときの再接続に使う。プロセスの制御(起動・停止)は cli_unit が受け持ち、
ここはファイルとデータの扱いだけにする。排他制御は呼び出し側で行う。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

import psutil

from .files import write_json

# 保存したプロセス作成時刻と一致とみなす誤差(秒)。
# 同じ値を同じ API で読むので本来は完全一致する。PID の使い回しを見分けるためのもの
CREATE_TIME_TOLERANCE = 0.01


@dataclass(frozen=True)
class RunRecord:
    """runs.json の1件。"""

    pid: int
    create_time: float
    started_at: float

    def is_same_process(self, actual_create_time: float | None) -> bool:
        """今その PID で動いているプロセスの作成時刻が、保存したものと一致するか。

        PID は使い回されるので、作成時刻まで一致したものだけを本人とみなす。
        """
        return (
            actual_create_time is not None
            and abs(actual_create_time - self.create_time) <= CREATE_TIME_TOLERANCE
        )


def process_create_time(pid: int) -> float | None:
    """プロセスの作成時刻。プロセスがない・取得できないときは None。"""
    try:
        return psutil.Process(pid).create_time()
    except psutil.Error:
        return None


class RunsFile:
    """runs.json(ユニットの id -> RunRecord)。"""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[str, RunRecord]:
        """保存した実行情報。ファイルがない・壊れているときは空。

        実行情報が読めなくても再接続できないだけなので、例外にしない。
        形式の合わないレコードは飛ばす。
        """
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        records = {}
        for unit_id, rec in data.items():
            try:
                records[unit_id] = RunRecord(
                    pid=int(rec["pid"]),
                    create_time=float(rec["create_time"]),
                    started_at=float(rec["started_at"]),
                )
            except (KeyError, TypeError, ValueError):
                continue
        return records

    def save(self, records: dict[str, RunRecord]) -> None:
        write_json(self.path, {k: asdict(r) for k, r in records.items()})
