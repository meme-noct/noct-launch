import json

import psutil
import pytest

from noct_launch.core.runs import (
    CREATE_TIME_TOLERANCE,
    RunRecord,
    RunsFile,
    process_create_time,
)


def test_save_and_load_roundtrip(tmp_path):
    """保存した実行情報を、次の起動でそのまま読み戻せること(再接続の前提)。"""
    f = RunsFile(tmp_path / "runs.json")
    records = {"web": RunRecord(pid=123, create_time=1.5, started_at=2.0)}
    f.save(records)
    assert f.load() == records


def test_load_missing_file_is_empty(tmp_path):
    """実行情報がまだない(初回の起動)ときに、例外にならず空として扱うこと。"""
    assert RunsFile(tmp_path / "runs.json").load() == {}


@pytest.mark.parametrize("text", ["not json", "[1, 2]", '"str"', ""])
def test_load_broken_file_is_empty(tmp_path, text):
    """実行情報が壊れていても、ランチャーの起動を止めず、再接続しないだけにすること。"""
    path = tmp_path / "runs.json"
    path.write_text(text, encoding="utf-8")
    assert RunsFile(path).load() == {}


def test_load_skips_only_invalid_records(tmp_path):
    """一部のレコードが壊れていても、正しいレコードまで捨てて再接続できなくならないこと。"""
    path = tmp_path / "runs.json"
    ok = {"pid": 1, "create_time": 2.0, "started_at": 3.0}
    data = {
        "ok": ok,
        "missing": {"pid": 1, "create_time": 2.0},
        "bad-type": {"pid": "a", "create_time": 2.0, "started_at": 3.0},
        "not-dict": [1, 2, 3],
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    assert RunsFile(path).load() == {"ok": RunRecord(1, 2.0, 3.0)}


def test_is_same_process_uses_tolerance():
    """PID が使い回された別のプロセスを本人とみなさない(作成時刻が誤差を超えたら別物)こと。"""
    rec = RunRecord(pid=1, create_time=100.0, started_at=0.0)
    assert rec.is_same_process(100.0)
    assert rec.is_same_process(100.0 + CREATE_TIME_TOLERANCE / 2)
    assert not rec.is_same_process(100.0 + CREATE_TIME_TOLERANCE * 2)
    assert not rec.is_same_process(None)


def test_process_create_time_of_missing_process_is_none():
    """終了済み・存在しない PID で例外にならず、照合に失敗する(None)扱いになること。"""
    me = psutil.Process()
    assert process_create_time(me.pid) == me.create_time()
    # Windows の PID は4の倍数なので、4の倍数でない大きな値は存在しない
    assert process_create_time(2**31 - 1) is None
