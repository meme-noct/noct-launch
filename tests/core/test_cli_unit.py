"""CLI 型(core/cli_unit.py)のテスト: 起動・停止・計測、作業フォルダ、ランチャーの終了に
巻き込まないことと再接続。操作は UnitManager 経由で動かす。
"""

import json
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest
from helpers import BREAKABLE, EXIT0, EXIT3, PY, SLEEPER, TREE, pyc, unit, wait_until

from noct_launch.core import cli_unit
from noct_launch.core.manager import UnitManager
from noct_launch.core.paths import DataPaths

# ---- 起動・停止・計測 --------------------------------------------------------


def test_start_stop(mgr):
    """起動・停止で状態とプロセスの実体が一致し、実行中の二重起動を拒否すること。"""
    p = mgr.create(unit(SLEEPER))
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
    p = mgr.create(unit(TREE))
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
    p = mgr.create(unit(SLEEPER))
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
    """自分で終了した CLI 型ユニットについて、正常終了と異常終了を画面で区別できること。"""
    p = mgr.create(unit(cmd))
    mgr.start(p.id)
    st = wait_until(lambda: (s := mgr.status(p.id))["state"] != "running" and s)
    assert st == {"state": state, "exit_code": code}


def test_log_captures_output(mgr):
    """子の出力と起動マーカーがログに残ること。"""
    cmd = EXIT0.replace("print('bye')", "print('v=42')")
    p = mgr.create(unit(cmd))
    mgr.start(p.id)
    wait_until(lambda: "v=42" in mgr.read_log(p.id))
    assert "===== start" in mgr.read_log(p.id)


def test_each_start_writes_new_log_file(mgr, monkeypatch):
    """ログを起動ごとのファイルに分け、前回の実行のログを上書きしないこと。"""
    stamps = iter(["2026-01-01_000001", "2026-01-01_000002"])
    orig = mgr.logs.path
    monkeypatch.setattr(
        mgr.logs, "path", lambda unit_id, s=None: orig(unit_id, s or next(stamps))
    )
    p = mgr.create(unit(EXIT0))
    for _ in range(2):
        mgr.start(p.id)
        wait_until(lambda: mgr.status(p.id)["state"] != "running")
    files = sorted(f.name for f in mgr.logs.dir.glob(f"{p.id}.*.log"))
    assert files == [f"{p.id}.2026-01-01_000001.log", f"{p.id}.2026-01-01_000002.log"]
    # 起動行にもコマンド文字列(print('bye'))が出るので、行全体の一致で数える
    assert mgr.read_log(p.id).splitlines().count("bye") == 2


def test_started_program_env_has_no_own_venv(mgr, own_venv):
    """起動する子にも、ランチャーの venv の除去が適用されること。"""
    other = own_venv[2]
    code = (
        "import os; print('venv=' + os.environ.get('VIRTUAL_ENV', 'none')); "
        "print('path=' + os.environ['PATH'])"
    )
    p = mgr.create(unit(pyc(code)))
    mgr.start(p.id)
    # 起動行にもコマンド文字列が出るので、行全体の一致で子の出力を待つ
    # (PATH が無関係なパスだけになっていること)
    wait_until(lambda: f"path={other}" in mgr.read_log(p.id).splitlines())
    assert "venv=none" in mgr.read_log(p.id).splitlines()


@pytest.mark.parametrize("wt", ["wt.exe", None])
def test_open_terminal_env_has_no_own_venv(mgr, own_venv, monkeypatch, tmp_path, wt):
    """ターミナルを開く経路(wt と cmd の両方)でも、
    ランチャーの venv が引き継がれないこと。
    """
    calls = []
    monkeypatch.setattr(cli_unit.shutil, "which", lambda _: wt)
    monkeypatch.setattr(cli_unit.subprocess, "Popen", lambda *a, **kw: calls.append(kw))
    monkeypatch.setattr(cli_unit.foreground, "snapshot", lambda *a: set())
    monkeypatch.setattr(cli_unit.foreground, "front_new_window", lambda *a, **kw: None)
    p = mgr.create(unit(pyc("pass")))
    mgr.open_terminal(p.id)
    assert "VIRTUAL_ENV" not in calls[0]["env"]
    assert calls[0]["env"]["PATH"] == own_venv[2]


def test_sampling(mgr):
    """UI に表示するプロセス数・CPU・メモリと履歴が残ること。"""
    p = mgr.create(unit(SLEEPER))
    mgr.start(p.id)
    run = mgr.cli_unit._runs[p.id]
    mgr.cli_unit.sample(run)
    mgr.cli_unit.sample(run)
    st = mgr.status(p.id)
    assert st["nproc"] >= 1  # venv の python.exe ランチャーのため 1 とは限らない
    assert st["mem"] > 0
    assert len(st["cpu_hist"]) == 2 and st["cpu"] >= 0


def _cwd_of_started(mgr, command, **kw):
    cmd = pyc("import os; print('cwd=' + os.getcwd())")
    p = mgr.create(unit(command or cmd, **kw))
    mgr.start(p.id)
    wait_until(lambda: mgr.status(p.id)["state"] != "running")
    return mgr.read_log(p.id)


def test_cwd_defaults_to_command_parent(mgr):
    """作業フォルダが常にコマンドの親フォルダになり、
    実行ファイルの場所を基準に相対パスを解決する CLI プログラムが動くこと。
    """
    log = _cwd_of_started(mgr, None)
    assert f"cwd={Path(sys.executable).parent}" in log


def test_explicit_cwd_wins(mgr, tmp_path):
    """利用者が指定した作業フォルダが、既定値(コマンドの親フォルダ)より優先され、
    📁 / ターミナルが開くフォルダも起動時と同じになること。
    """
    d = tmp_path / "w"
    d.mkdir()
    log = _cwd_of_started(mgr, None, cwd=str(d))
    assert f"cwd={d}" in log
    assert mgr.cli_unit.workdir(mgr.list()[0].id) == str(d)


# ---- ランチャーの終了に巻き込まない・再接続 ----------------------------------


def _kill_tree(pid: int) -> None:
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


def _start_in_other_launcher(home: Path, command: str) -> tuple[str, int]:
    """別プロセスのランチャーでユニットを起動し、そのランチャーを強制終了する。

    (ユニットの id, 子の PID) を返す。子は動き続けている想定。
    """
    code = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from noct_launch.core.manager import UnitManager\n"
        "from noct_launch.core.models import UnitIn\n"
        f"m = UnitManager(Path({str(home)!r}))\n"
        f"p = m.create(UnitIn(id='t', name='t', command={command!r}))\n"
        "m.start(p.id)\n"
        "print(p.id, m.status(p.id)['pid'], flush=True)\n"
        "time.sleep(600)\n"
    )
    launcher = subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, text=True
    )
    try:
        unit_id, child = launcher.stdout.readline().split()
    finally:
        launcher.kill()  # TerminateProcess: 終了処理の走らない強制終了
        launcher.wait()
        launcher.stdout.close()
    return unit_id, int(child)


def test_graceful_stop_reaches_own_console(mgr, monkeypatch):
    """子を専用コンソールで起動しても、停止時の CTRL_BREAK が届き、
    いきなり強制終了せずに後片付けの機会を与えられること。
    """
    monkeypatch.setattr(cli_unit, "STOP_TIMEOUT", 20)
    p = mgr.create(unit(BREAKABLE))
    mgr.start(p.id)
    wait_until(lambda: "ready" in mgr.read_log(p.id))
    t0 = time.monotonic()
    mgr.stop(p.id)
    assert time.monotonic() - t0 < 10  # タイムアウト待ちの強制終了ではない
    assert "got break" in mgr.read_log(p.id)


def test_survives_launcher_kill_and_reattaches(tmp_path, monkeypatch):
    """ランチャーが強制終了されても子は動き続け、次に起動したランチャーが
    同じプロセスを実行中として引き継ぎ、穏やかに停止できること。
    """
    monkeypatch.setattr(cli_unit, "STOP_TIMEOUT", 20)
    unit_id, child = _start_in_other_launcher(tmp_path, BREAKABLE)
    try:
        assert psutil.pid_exists(child)
        m = UnitManager(tmp_path)
        st = m.status(unit_id)
        assert st["state"] == "running" and st["pid"] == child
        assert st["uptime"] >= 0
        wait_until(lambda: "ready" in m.read_log(unit_id))

        m.stop(unit_id)
        assert m.status(unit_id)["state"] == "stopped"
        assert "got break" in m.read_log(unit_id)
        assert not psutil.pid_exists(child)
        # 止めたものは次の起動で再接続しない
        assert (
            json.loads(DataPaths(tmp_path).runs_file.read_text(encoding="utf-8")) == {}
        )
    finally:
        _kill_tree(child)


def test_reattached_unit_reports_exit_code(tmp_path):
    """引き継いだプロセスが自分で終了したときも、正常終了と異常終了を区別できること。"""
    flag = tmp_path / "quit.flag"
    cmd = (
        f'{PY} -c "import os,sys,time; '
        f"[time.sleep(0.1) for _ in iter(lambda: os.path.exists({str(flag)!r}), True)]; "
        f'sys.exit(3)"'
    )
    unit_id, child = _start_in_other_launcher(tmp_path, cmd)
    try:
        m = UnitManager(tmp_path)
        assert m.status(unit_id)["state"] == "running"
        flag.touch()
        st = wait_until(lambda: (s := m.status(unit_id))["state"] != "running" and s)
        assert st == {"state": "crashed", "exit_code": 3}
    finally:
        _kill_tree(child)


def _write_runs(home: Path, data) -> None:
    text = data if isinstance(data, str) else json.dumps(data)
    DataPaths(home).runs_file.write_text(text, encoding="utf-8")


def test_reattach_rejects_reused_or_dead_pid(tmp_path):
    """実行情報に保存した PID が別のプロセスに使い回されていたり、既に終了していたりする場合に、
    無関係なプロセスを自分のものとして扱わない(停止で殺さない)こと。
    """
    m = UnitManager(tmp_path)
    alive, dead = (m.create(unit(SLEEPER, name=n)).id for n in ("alive", "dead"))
    # 既に終了したプロセス(PID と作成時刻は終了前に控える)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone_ct = psutil.Process(gone.pid).create_time()
    gone.wait()
    me = psutil.Process()
    _write_runs(
        tmp_path,
        {
            # 生きているが作成時刻が違う = PID の使い回し(ここではテスト自身)
            alive: {
                "pid": me.pid,
                "create_time": me.create_time() - 100,
                "started_at": 0,
            },
            dead: {"pid": gone.pid, "create_time": gone_ct, "started_at": 0},
        },
    )

    m2 = UnitManager(tmp_path)
    assert m2.status(alive)["state"] == "stopped"
    assert m2.status(dead)["state"] == "stopped"
    m2.stop_all()  # 管理下にないので何も起きない
    assert me.is_running()
    assert json.loads(DataPaths(tmp_path).runs_file.read_text(encoding="utf-8")) == {}


@pytest.mark.parametrize(
    "data",
    ["not json", [1, 2], {"x": "y"}, {"__id__": {"pid": "a"}}, {"__id__": {}}],
)
def test_broken_runs_file_does_not_block_startup(tmp_path, data):
    """実行情報が壊れていても、ランチャーが起動できなくならないこと。"""
    unit_id = UnitManager(tmp_path).create(unit(SLEEPER)).id
    if isinstance(data, dict) and "__id__" in data:
        data = {unit_id: data["__id__"]}
    _write_runs(tmp_path, data)
    assert UnitManager(tmp_path).status(unit_id)["state"] == "stopped"
