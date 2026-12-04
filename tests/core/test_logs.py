"""ログファイル(core/logs.py)のテスト: デコード、日をまたぐ読み出し、掃除。"""

import os
import time

from helpers import EXIT0, prog


def test_log_decodes_mixed_utf8_and_oem(mgr):
    """UTF-8 と OEM コードページの行が混在しても、どちらも文字化けせず読めること。"""
    p = mgr.create(prog(EXIT0))
    path = mgr.logs.path(p.id)
    oem = "cp" + str(__import__("ctypes").windll.kernel32.GetOEMCP())
    # 自前の UTF-8 の行と、cmd.exe のような OEM コードページの行が混在するログ
    path.write_bytes(
        "日本語utf8\n".encode() + "指定されたパス".encode(oem, "replace") + b"\n"
    )
    assert (
        mgr.read_log(p.id)
        == "日本語utf8\n" + "指定されたパス".encode(oem, "replace").decode(oem) + "\n"
    )


def test_log_spans_days_and_purges_old(mgr):
    """日をまたぐログが続けて読め、保存期間を過ぎたファイルだけが削除されること。"""
    p = mgr.create(prog(EXIT0))
    old = mgr.logs.path(p.id, "2000-01-01")
    prev = mgr.logs.path(p.id, "2026-01-01")
    old.write_bytes(b"old\n")
    prev.write_bytes(b"prev\n")
    mgr.logs.path(p.id).write_bytes(b"today\n")
    # 15日前のファイルだけ期限切れにする
    t = time.time() - 15 * 86400
    os.utime(old, (t, t))
    mgr.logs.purge()
    assert not old.exists()
    assert prev.exists()
    assert mgr.read_log(p.id) == "prev\ntoday\n"


def test_log_strips_ansi_escapes(mgr):
    """ブラウザのログ表示に、色指定などのエスケープシーケンスがゴミとして出ないこと。"""
    p = mgr.create(prog(EXIT0))
    mgr.logs.path(p.id).write_bytes(
        b"\x1b[32m[INFO]\x1b[0m setup plugin\n\x1b]0;title\x07plain\n"
    )
    assert mgr.read_log(p.id) == "[INFO] setup plugin\nplain\n"


def test_log_files_are_read_in_time_order(mgr):
    """旧形式(日付なし・日付別)と起動ごとのログが混在しても、時系列順につながって読めること。"""
    p = mgr.create(prog(EXIT0))
    (mgr.logs.dir / f"{p.id}.log").write_bytes(b"legacy\n")
    mgr.logs.path(p.id, "2026-01-01_120000").write_bytes(b"run1\n")
    mgr.logs.path(p.id, "2026-01-01").write_bytes(b"daily\n")
    mgr.logs.path(p.id, "2026-01-02_090000").write_bytes(b"run2\n")
    assert mgr.read_log(p.id) == "legacy\ndaily\nrun1\nrun2\n"
