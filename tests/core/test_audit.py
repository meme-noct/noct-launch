"""監査ログ(core/audit.py)のテスト。"""

import os
import socket
import time

from noct_launch.core import audit
from noct_launch.core.audit import DeniedLog, OperationLog, describe_client


def test_record_appends_one_line_per_operation(tmp_path):
    """1操作が1行で残り、結果と詳細が読み取れること。
    改行を含むエラーメッセージでも行が割れると、後から grep や目視で追えなくなる。
    """
    log = OperationLog(tmp_path / "operations.log")
    log.record("start", "web", "ok")
    log.record("update", "web", "error", "line1\nline2")
    log.close()
    lines = (tmp_path / "operations.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert lines[0].endswith(" start web ok")
    assert lines[1].endswith(" update web error line1 line2")


def test_describe_client_finds_process_by_port():
    """接続元のポートから、接続したプロセス(ここではテスト自身)を特定できること。
    IP は常に 127.0.0.1 で手掛かりにならないため、「誰が」操作したかはこれで判別する。
    UA の改行・引用符・長さも、1行の書式を壊さないよう抑える。
    """
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        with socket.create_connection(srv.getsockname()) as cli:
            ip, port = cli.getsockname()
            text = describe_client(ip, port, 'a"b\nc' + "x" * 500)
    assert text.startswith(f"client={ip}:{port} pid={os.getpid()} proc=")
    assert "\n" not in text and text.count('"') == 2
    assert len(text) < 400


def test_describe_client_unknown():
    """接続元が分からない・プロセスを引けない場合も、例外にならず「?」で埋まること。
    記録のために本来の操作を失敗させない。
    """
    assert describe_client(None, None, "ua") == "client=?"
    assert "pid=?" in describe_client("127.0.0.1", 1, None)


def _denied(log, reason="no-token", ua="ua", path="/api/programs", host="h"):
    log.record(reason, "GET", path, "127.0.0.1", 1, ua, {"host": host})


def test_denied_collapses_repeats_and_reports_count(tmp_path):
    """同じ理由・接続元・UA の拒否は、時間枠内で1行にまとまり、省いた回数が次の行に残ること。
    再起動後の古いブラウザタブが2秒ごとに 401 を起こしても、ログが埋まらず、
    しかも別の理由・別のクライアントの試行は見落とさないようにする。
    """
    log = DeniedLog(tmp_path / "denied.log", window=0.2)
    for _ in range(5):
        _denied(log)
    _denied(log, reason="bad-host")  # 理由が違えば別
    _denied(log, ua="curl")  # UA が違えば別
    time.sleep(0.3)
    _denied(log)  # 枠を過ぎたので書く。省いた4回を添える
    log.close()
    lines = (tmp_path / "denied.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4
    assert "suppressed" not in "".join(lines[:3])
    assert lines[3].endswith("suppressed=4")


def test_denied_sanitizes_attacker_controlled_values(tmp_path):
    """パス・Host など相手が決められる値に改行や長い文字列があっても、1行・短いままであること。
    攻撃者がログに偽の行を紛れ込ませたり、ファイルを膨らませたりできないようにする。
    """
    log = DeniedLog(tmp_path / "denied.log")
    _denied(log, path="/a\nFAKE LINE", host='x"\r\n' + "y" * 1000)
    log.close()
    lines = (tmp_path / "denied.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert len(lines[0]) < 800


def test_rotates_when_over_size(tmp_path, monkeypatch):
    """上限サイズを超えたら世代を送り、古い世代は上限の数までしか残らないこと。
    記録を無制限に増やさない(ローテーションを入れた理由)ことを守る。
    """
    monkeypatch.setattr(audit, "MAX_BYTES", 200)
    monkeypatch.setattr(audit, "BACKUP_COUNT", 2)
    log = OperationLog(tmp_path / "operations.log")
    for i in range(50):
        log.record("start", f"p{i}", "ok")
    log.close()
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["operations.log", "operations.log.1", "operations.log.2"]


def test_unwritable_path_does_not_raise(tmp_path):
    """記録先を作れなくても例外にならないこと。
    ログが書けないことで、起動・停止などの本来の操作まで失敗させないため。
    """
    blocker = tmp_path / "file"
    blocker.write_text("x")
    log = OperationLog(blocker / "operations.log")  # 親がファイルなので作れない
    log.record("start", "web", "ok")
    log.close()
