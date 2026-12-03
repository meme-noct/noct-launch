import os
import sys
import time
from pathlib import Path

import psutil
import pytest
from conftest import EXIT0, EXIT3, PY, SLEEPER, TREE, prog, wait_until

from noct_launch import manager
from noct_launch.manager import Manager, clean_env, default_cwd


def test_crud_persists(tmp_path):
    """登録・編集・削除がファイルに保存され、
    ランチャーを起動し直しても反映されていること。
    """
    m = Manager(tmp_path)
    p = m.create(prog(SLEEPER, name="a", env={"K": "V"}))
    m.update(p.id, prog(SLEEPER, name="b"))
    assert [x.name for x in Manager(tmp_path).list()] == ["b"]

    m.delete(p.id)
    assert Manager(tmp_path).list() == []
    with pytest.raises(KeyError):
        m.get(p.id)


def _names(home) -> list[str]:
    return [p.name for p in Manager(home).list()]


def test_new_programs_get_sequential_order(tmp_path):
    """表示順が常に 0 始まりの連番に保たれ、削除で欠番が残らないこと。"""
    m = Manager(tmp_path)
    for n in "abc":
        m.create(prog(SLEEPER, name=n))
    assert [p.order for p in m.list()] == [0, 1, 2]
    m.delete(m.list()[0].id)  # 欠番ができても詰め直される
    assert [(p.name, p.order) for p in m.list()] == [("b", 0), ("c", 1)]


def test_update_keeps_position(tmp_path):
    """編集しただけでアプリが一覧の別の位置へ移動しないこと。"""
    m = Manager(tmp_path)
    a, b = m.create(prog(SLEEPER, name="a")), m.create(prog(SLEEPER, name="b"))
    m.update(a.id, prog(SLEEPER, name="a2"))
    assert _names(tmp_path) == ["a2", "b"]
    assert m.get(a.id).order == 0 and m.get(b.id).order == 1


def test_reorder_persists(tmp_path):
    """並び替えた結果が保存され、再起動後も同じ順で表示されること。"""
    m = Manager(tmp_path)
    ids = [m.create(prog(SLEEPER, name=n)).id for n in "abc"]
    m.reorder([ids[2], ids[0], ids[1]])
    assert [p.order for p in m.list()] == [0, 1, 2]
    assert _names(tmp_path) == ["c", "a", "b"]


def test_reorder_ignores_unknown_duplicate_and_missing(tmp_path):
    """画面の一覧が古いなどで不完全な id 列が届いても、
    アプリが消えたり重複したりしないこと。
    """
    m = Manager(tmp_path)
    c = [m.create(prog(SLEEPER, name=n)).id for n in "abc"][2]
    # 未知 id・重複は無視。指定のなかった a, b は元の順で後ろへ
    m.reorder(["nope", c, c])
    assert _names(tmp_path) == ["c", "a", "b"]
    m.reorder([])
    assert _names(tmp_path) == ["c", "a", "b"]


def _write_raw(home, entries: list[dict]) -> None:
    import json

    (home / "programs.json").write_text(json.dumps(entries), encoding="utf-8")


def _raw(id: str, **kw) -> dict:
    return {"id": id, "name": id, "command": "x", **kw}


MISSING = object()  # order キー自体が無い


@pytest.mark.parametrize(
    "orders, expected",
    [
        # order 項目なし(旧形式): ファイル上の順
        ([MISSING, MISSING, MISSING], ["a", "b", "c"]),
        # 飛び番・負数: 昇順に詰め直す
        ([50, -3, 7], ["b", "c", "a"]),
        # 重複: 同値はファイル上の順
        ([1, 1, 0], ["c", "a", "b"]),
        # 不正値(文字列・null・bool・NaN相当・配列)は末尾でファイル順
        (["x", 0, None], ["b", "a", "c"]),
        ([True, 1, [2]], ["b", "a", "c"]),
        ([1.5, 0.5, 1e999], ["b", "a", "c"]),
    ],
)
def test_load_repairs_bad_order(tmp_path, orders, expected):
    """旧形式や手編集で order が壊れた programs.json でも、
    起動に失敗せず順序を修復できること。
    """
    _write_raw(
        tmp_path,
        [
            _raw(n, **({} if o is MISSING else {"order": o}))
            for n, o in zip("abc", orders, strict=True)
        ],
    )

    m = Manager(tmp_path)  # 例外にならない
    assert [p.name for p in m.list()] == expected
    assert [p.order for p in m.list()] == [0, 1, 2]
    # 保存し直すと連番で書き出される
    m.reorder([p.id for p in m.list()])
    import json

    saved = json.loads((tmp_path / "programs.json").read_text(encoding="utf-8"))
    assert [d["order"] for d in saved] == [0, 1, 2]
    assert _names(tmp_path) == expected


def test_start_stop(mgr):
    """起動・停止で状態とプロセスの実体が一致し、実行中の二重起動を拒否すること。"""
    p = mgr.create(prog(SLEEPER, stop_timeout=0.5))
    assert mgr.status(p.id)["state"] == "stopped"
    mgr.start(p.id)
    st = mgr.status(p.id)
    assert st["state"] == "running"
    with pytest.raises(RuntimeError):
        mgr.start(p.id)

    mgr.stop(p.id)
    assert mgr.status(p.id)["state"] == "stopped"
    assert not psutil.pid_exists(st["pid"])


def test_stop_kills_whole_tree(mgr):
    """停止したときに孫プロセスが取り残されないこと。"""
    p = mgr.create(prog(TREE, stop_timeout=0.5))
    mgr.start(p.id)
    wait_until(lambda: "hello" in mgr.read_log(p.id))
    root = psutil.Process(mgr.status(p.id)["pid"])
    tree = [root, *root.children(recursive=True)]
    # Windows の venv の python.exe は、実体のインタプリタを別プロセスで起動する
    # ランチャーにすぎない。python 1つでも2プロセスに見えるので >= で比べる。
    assert len(tree) >= 2

    mgr.stop(p.id)
    wait_until(lambda: not any(x.is_running() for x in tree), timeout=5)


def test_restart_gives_new_process(mgr):
    """再起動で古いプロセスが終了し、新しいプロセスに入れ替わること。"""
    p = mgr.create(prog(SLEEPER, stop_timeout=0.5))
    mgr.start(p.id)
    old = mgr.status(p.id)["pid"]
    mgr.restart(p.id)
    st = mgr.status(p.id)
    assert st["state"] == "running" and st["pid"] != old
    assert not psutil.pid_exists(old)


@pytest.mark.parametrize(
    "cmd,state,code", [(EXIT0, "exited", 0), (EXIT3, "crashed", 3)]
)
def test_exit_states(mgr, cmd, state, code):
    """自分で終了したプログラムについて、正常終了と異常終了を画面で区別できること。"""
    p = mgr.create(prog(cmd))
    mgr.start(p.id)
    st = wait_until(lambda: (s := mgr.status(p.id))["state"] != "running" and s)
    assert st == {"state": state, "exit_code": code}


def test_log_captures_output_and_env(mgr):
    """子の出力と起動マーカーがログに残り、設定した環境変数が子に渡ること。"""
    cmd = EXIT0.replace("print('bye')", "import os; print('v=' + os.environ['NL_X'])")
    p = mgr.create(prog(cmd, env={"NL_X": "42"}))
    mgr.start(p.id)
    wait_until(lambda: "v=42" in mgr.read_log(p.id))
    assert "===== start" in mgr.read_log(p.id)


@pytest.fixture
def own_venv(monkeypatch, tmp_path):
    """`uv run` で起動したのと同じ状態を作り、(venv, Scripts, 無関係なパス) を返す。"""
    venv = tmp_path / "venv"
    scripts = venv / "Scripts"
    other = str(tmp_path / "other")
    monkeypatch.setattr(sys, "prefix", str(venv))
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "base"))
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    # 表記ゆれ(大文字・末尾の区切り)があっても取り除けること
    monkeypatch.setenv(
        "PATH", os.pathsep.join([str(scripts).upper() + "\\", other, str(scripts)])
    )
    return str(venv), str(scripts), other


def test_clean_env_removes_own_venv(own_venv):
    """ランチャーの venv の設定が子に漏れて、
    子の python や uv が誤った venv を使うのを防ぐ。
    """
    _, _, other = own_venv
    env = clean_env()
    assert "VIRTUAL_ENV" not in env
    assert env["PATH"] == other
    assert "VIRTUAL_ENV" in os.environ  # ランチャー自身の環境は変えない


def test_clean_env_keeps_other_virtual_env(own_venv, monkeypatch, tmp_path):
    """ランチャーと無関係な VIRTUAL_ENV まで消してしまわないこと。"""
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "another"))
    assert clean_env()["VIRTUAL_ENV"] == str(tmp_path / "another")


def test_clean_env_outside_venv_is_unchanged(own_venv, monkeypatch):
    """venv の外で動かしたときは、環境変数に手を加えないこと。"""
    monkeypatch.setattr(sys, "base_prefix", sys.prefix)
    assert clean_env() == dict(os.environ)


@pytest.mark.parametrize("override", [None, "explicit"])
def test_started_program_env_has_no_own_venv(mgr, own_venv, override):
    """起動する子にも venv の除去が適用され、
    かつプログラム設定の env が優先されること。
    """
    other = own_venv[2]
    code = (
        "import os; print('venv=' + os.environ.get('VIRTUAL_ENV', 'none')); "
        "print('path=' + os.environ['PATH'])"
    )
    cmd = f'{PY} -c "{code}"'
    # プログラム設定の env で指定した VIRTUAL_ENV は、そのまま渡る
    env = {"VIRTUAL_ENV": override} if override else {}
    p = mgr.create(prog(cmd, env=env))
    mgr.start(p.id)
    # 起動行にもコマンド文字列が出るので、行全体の一致で子の出力を待つ
    # (PATH が無関係なパスだけになっていること)
    wait_until(lambda: f"path={other}" in mgr.read_log(p.id).splitlines())
    assert f"venv={override or 'none'}" in mgr.read_log(p.id).splitlines()


@pytest.mark.parametrize("wt", ["wt.exe", None])
def test_open_terminal_env_has_no_own_venv(mgr, own_venv, monkeypatch, tmp_path, wt):
    """ターミナルを開く経路(wt と cmd の両方)でも、
    ランチャーの venv が引き継がれないこと。
    """
    calls = []
    monkeypatch.setattr(manager.shutil, "which", lambda _: wt)
    monkeypatch.setattr(manager.subprocess, "Popen", lambda *a, **kw: calls.append(kw))
    monkeypatch.setattr(manager.foreground, "snapshot", lambda *a: set())
    monkeypatch.setattr(manager.foreground, "front_new_window", lambda *a, **kw: None)
    p = mgr.create(prog(EXIT0, cwd=str(tmp_path)))
    mgr.open_terminal(p.id)
    assert "VIRTUAL_ENV" not in calls[0]["env"]
    assert calls[0]["env"]["PATH"] == own_venv[2]


def test_sampling(mgr):
    """UI に表示するプロセス数・CPU・メモリと履歴が記録されること。"""
    p = mgr.create(prog(SLEEPER, stop_timeout=0.5))
    mgr.start(p.id)
    run = mgr._runs[p.id]
    mgr._sample_one(run)
    mgr._sample_one(run)
    st = mgr.status(p.id)
    assert st["nproc"] >= 1  # venv の python.exe ランチャーのため 1 とは限らない
    assert st["mem"] > 0
    assert len(st["cpu_hist"]) == 2 and st["cpu"] >= 0


def test_delete_stops_running(mgr):
    """実行中のアプリを削除しても、管理できないプロセスが残らないこと。"""
    p = mgr.create(prog(SLEEPER, stop_timeout=0.5))
    mgr.start(p.id)
    pid = mgr.status(p.id)["pid"]
    mgr.delete(p.id)
    assert not psutil.pid_exists(pid)


def _cwd_of_started(mgr, command, **kw):
    cmd = f"{PY} -c \"import os; print('cwd=' + os.getcwd())\""
    p = mgr.create(prog(command or cmd, **kw))
    mgr.start(p.id)
    wait_until(lambda: mgr.status(p.id)["state"] != "running")
    return mgr.read_log(p.id)


def test_cwd_defaults_to_command_parent(mgr):
    """作業フォルダ未設定でも、
    実行ファイルの場所を基準に相対パスを解決するプログラムが動くこと。
    """
    log = _cwd_of_started(mgr, None)
    assert f"cwd={Path(sys.executable).parent}" in log


def test_explicit_cwd_wins(mgr, tmp_path):
    """利用者が指定した作業フォルダが、既定値より優先されること。"""
    d = tmp_path / "w"
    d.mkdir()
    log = _cwd_of_started(mgr, None, cwd=str(d))
    assert f"cwd={d}" in log


def test_default_cwd_helper(tmp_path):
    """フォルダを確定できないコマンド(PATH 検索や存在しないパス)では、
    作業フォルダを推測しないこと。
    """
    assert default_cwd(f'"{sys.executable}" -x') == str(Path(sys.executable).parent)
    assert default_cwd("python x.py") is None
    assert default_cwd(str(tmp_path / "nope" / "a.exe")) is None


def test_log_decodes_mixed_utf8_and_oem(mgr):
    """UTF-8 と OEM コードページの行が混在しても、どちらも文字化けせず読めること。"""
    p = mgr.create(prog(EXIT0))
    path = mgr.log_path(p.id)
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
    old = mgr.log_path(p.id, "2000-01-01")
    prev = mgr.log_path(p.id, "2026-01-01")
    old.write_bytes(b"old\n")
    prev.write_bytes(b"prev\n")
    mgr.log_path(p.id).write_bytes(b"today\n")
    # 15日前のファイルだけ期限切れにする
    t = time.time() - 15 * 86400
    os.utime(old, (t, t))
    mgr.purge_logs()
    assert not old.exists()
    assert prev.exists()
    assert mgr.read_log(p.id) == "prev\ntoday\n"


def test_log_strips_ansi_escapes(mgr):
    """ブラウザのログ表示に、色指定などのエスケープシーケンスがゴミとして出ないこと。"""
    p = mgr.create(prog(EXIT0))
    mgr.log_path(p.id).write_bytes(
        b"\x1b[32m[INFO]\x1b[0m setup plugin\n\x1b]0;title\x07plain\n"
    )
    assert mgr.read_log(p.id) == "[INFO] setup plugin\nplain\n"
