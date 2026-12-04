"""カスタム型の項目(仮想環境など)の状態判定・操作・統計・保存形式のテスト。"""

import json
import time
from dataclasses import replace

import psutil
import pytest
from conftest import PY, SLEEPER, prog, wait_until
from pydantic import ValidationError

from noct_launch import custom, manager
from noct_launch.manager import Commands, Manager, ProgramIn


def pyc(code: str) -> str:
    """python -c のコマンド文字列(code に " は使えない)。"""
    return f'{PY} -c "{code}"'


@pytest.fixture
def env(tmp_path, monkeypatch):
    """フラグファイルの有無を「仮想環境が動いているか」に見立てたコマンド一式。"""
    monkeypatch.setattr(manager, "WAIT_POLL_INTERVAL", 0.1)
    flag = tmp_path / "up.flag"
    f = repr(str(flag))
    cmds = {
        "start": pyc(f"open({f},'w').close(); print('started')"),
        "stop": pyc(f"import os; os.remove({f}); print('stopped')"),
        "status": pyc(
            f"import os,sys; e=os.path.exists({f}); "
            "print('Up' if e else 'Off'); sys.exit(0 if e else 1)"
        ),
    }
    return flag, cmds


def custom_prog(cmds: dict, **kw) -> ProgramIn:
    return ProgramIn(name="vm", kind="custom", commands=Commands(**{**cmds, **kw}))


def wait_idle(mgr, pid):
    """操作が終わり、「起動中」「停止中」の待ちも終わるまで待つ。"""
    return wait_until(
        lambda: (
            (s := mgr.status(pid))["state"]
            not in ("starting", "stopping", "restarting")
            and s
        )
    )


# ---- 状態 ---------------------------------------------------------------


def test_status_follows_exit_code(mgr, env):
    """状態コマンドの終了コードで実行中・停止を判定し、出力1行目を詳しい状態として出すこと
    (docs/custom-commands.md の取り決め)。
    """
    flag, cmds = env
    p = mgr.create(custom_prog(cmds))
    mgr.check_status(p.id)
    assert mgr.status(p.id) == {
        "state": "stopped",
        "busy": False,
        "detail": "Off",
        "error": "",
    }
    flag.touch()
    mgr.check_status(p.id)
    st = mgr.status(p.id)
    assert st["state"] == "running" and st["detail"] == "Up"


def test_status_before_first_check_is_unknown(mgr, env):
    """まだ一度も状態を取れていないのに、停止などと断定して表示しないこと。"""
    p = mgr.create(custom_prog(env[1]))
    assert mgr.status(p.id)["state"] == "unknown"


def test_status_timeout_is_unknown_and_killed(mgr, tmp_path):
    """状態コマンドが固まっても、結果を「不明」とし、
    固まったプロセスを残さない(定期実行で溜まっていかない)こと。
    """
    mgr.settings = replace(mgr.settings, check_timeout=0.5)
    pidfile = repr(str(tmp_path / "pid.txt"))
    hang = pyc(
        f"import os,time; open({pidfile},'w').write(str(os.getpid())); time.sleep(60)"
    )
    p = mgr.create(custom_prog({"start": "x", "stop": "x", "status": hang}))
    mgr.check_status(p.id)
    assert mgr.status(p.id)["state"] == "unknown"
    child = int((tmp_path / "pid.txt").read_text())
    wait_until(lambda: not psutil.pid_exists(child), timeout=5)


def test_status_check_does_not_overlap(mgr, env):
    """前回の状態コマンドが終わる前に次を起動しないこと(遅いコマンドが溜まらないように)。"""
    p = mgr.create(custom_prog(env[1]))
    _, st = mgr._custom(p.id)
    st.busy.add("status")  # 前回の実行がまだ終わっていない
    mgr.check_status(p.id)
    assert st.state is None  # 実行されていない


# ---- 操作 ---------------------------------------------------------------


def test_start_runs_in_background(mgr, env):
    """時間のかかる起動コマンドでも API を待たせず、終わるまでは「起動中」として
    ほかの操作を受け付けないこと。結果はログに残ること。
    """
    flag, cmds = env
    slow = pyc(f"import time; time.sleep(1); open({str(flag)!r},'w').close()")
    p = mgr.create(custom_prog(cmds, start=slow))
    t0 = time.monotonic()
    mgr.start(p.id)
    assert time.monotonic() - t0 < 0.5
    st = mgr.status(p.id)
    assert st["state"] == "starting" and st["busy"]
    with pytest.raises(RuntimeError):
        mgr.stop(p.id)

    assert wait_idle(mgr, p.id)["state"] == "running"
    log = mgr.read_log(p.id)
    assert "===== start" in log and "===== exit code 0" in log


def test_keeps_starting_until_status_is_running(mgr, env):
    """起動コマンドが終わっても、状態が実行中になるまでは「起動中」と出すこと
    (VM の ps1 が終わってから ssh が通るまでに「停止」と出さない)。
    待つのは上限まで。待っている間は停止などの操作を受け付けること。
    """
    mgr.settings = replace(mgr.settings, transition_timeout=1.0)
    _, cmds = env
    p = mgr.create(custom_prog(cmds, start=pyc("pass")))  # フラグを作らない
    mgr.start(p.id)
    wait_until(lambda: not mgr.status(p.id)["busy"])
    assert mgr.status(p.id)["state"] == "starting"
    time.sleep(1.1)
    assert mgr.status(p.id)["state"] == "stopped"  # 上限を過ぎたら取得した状態


def test_failed_operation_reports_error(mgr, env):
    """起動コマンドの失敗を、一覧で分かるように知らせること。"""
    _, cmds = env
    p = mgr.create(custom_prog(cmds, start=pyc("import sys; sys.exit(3)")))
    mgr.start(p.id)
    st = wait_idle(mgr, p.id)
    assert "終了コード 3" in st["error"]
    assert "===== exit code 3" in mgr.read_log(p.id)


def test_restart_without_command_stops_then_starts(mgr, env):
    """再起動コマンドが空なら、停止して止まったのを確かめてから起動すること。"""
    flag, cmds = env
    flag.touch()
    p = mgr.create(custom_prog(cmds))
    mgr.restart(p.id)
    st = wait_idle(mgr, p.id)
    assert st["state"] == "running" and not st["error"]
    log = mgr.read_log(p.id)
    assert log.index("===== stop") < log.index("===== start")


def test_restart_command_is_used_when_set(mgr, env):
    """再起動コマンドを設定したときは、停止・起動ではなくそれを使うこと。"""
    flag, cmds = env
    flag.touch()
    p = mgr.create(custom_prog(cmds, restart=pyc("print('restarted')")))
    mgr.restart(p.id)
    wait_idle(mgr, p.id)
    log = mgr.read_log(p.id)
    assert "restarted" in log and "===== stop" not in log


def test_delete_does_not_touch_environment(mgr, env, tmp_path):
    """カスタム型の登録を消しても、仮想環境を止めない(停止コマンドを実行しない)こと。"""
    _, cmds = env
    marker = repr(str(tmp_path / "stopped.txt"))
    p = mgr.create(custom_prog(cmds, stop=pyc(f"open({marker},'w').close()")))
    mgr.delete(p.id)
    time.sleep(0.5)
    assert not (tmp_path / "stopped.txt").exists()


# ---- 統計・ログ・ターミナル ------------------------------------------------


def test_stats_are_parsed_when_running(mgr, env):
    """実行中は統計コマンドの出力から CPU・メモリを表示できること
    (docker stats の単位付きの出力をそのまま使えること)。
    """
    flag, cmds = env
    flag.touch()
    stats = pyc(
        "import json; print(json.dumps({'cpu': '12.5%', 'mem': '1.5GiB / 8GiB'}))"
    )
    p = mgr.create(custom_prog(cmds, stats=stats))
    mgr.check_status(p.id)
    st = mgr.status(p.id)
    assert st["cpu"] == 12.5 and st["mem"] == int(1.5 * 2**30)
    assert st["cpu_hist"] == [12.5]


@pytest.mark.parametrize(
    "text, expected",
    [
        ('{"cpu": 3, "mem": 1024}', (3.0, 1024)),
        ('{"cpu": "0.00%", "mem": "0B / 0B"}', (0.0, 0)),
        ('{"mem": "512 MiB", "extra": 1}', (None, 512 * 2**20)),
        ('{"cpu": 1.5, "mem": "2kB"}', (1.5, 2000)),
        ('\n{"cpu": 7}\nignored', (7.0, None)),
        # 解釈できないものは無視する(表示しない)
        ('{"cpu": true, "mem": -1}', (None, None)),
        ('{"cpu": "abc", "mem": "1 parsec"}', (None, None)),
        ("[1, 2]", (None, None)),
        ("not json", (None, None)),
        ("", (None, None)),
    ],
)
def test_parse_stats(text, expected):
    """統計コマンドの取り決め(1行目の JSON、cpu は %・mem はバイト、単位付き文字列も可)
    どおりに読み、壊れた出力でも落ちないこと。
    """
    assert custom.parse_stats(text) == expected


def test_log_command_output(mgr, env):
    """ログコマンドを設定したら、ログ画面にその出力(標準エラー出力も含む)を出すこと。"""
    _, cmds = env
    log = pyc("import sys; print('out line'); print('err line', file=sys.stderr)")
    p = mgr.create(custom_prog(cmds, log=log))
    text = mgr.read_log(p.id)
    assert "out line" in text and "err line" in text


def test_terminal_and_explorer(mgr, env, monkeypatch):
    """ターミナルは設定したコマンドを新しいコンソールで開き、
    未設定のときやフォルダを開く操作は、分かるエラーにすること。
    """
    calls = []
    monkeypatch.setattr(
        manager.subprocess, "Popen", lambda *a, **kw: calls.append((a, kw))
    )
    monkeypatch.setattr(manager.foreground, "snapshot", lambda *a: set())
    monkeypatch.setattr(manager.foreground, "front_new_window", lambda *a, **kw: None)
    _, cmds = env
    p = mgr.create(custom_prog(cmds, terminal="wt ssh user@vm"))
    mgr.open_terminal(p.id)
    assert calls[0][0][0] == "wt ssh user@vm"
    assert calls[0][1]["creationflags"] & manager.subprocess.CREATE_NEW_CONSOLE

    q = mgr.create(custom_prog(cmds))
    with pytest.raises(RuntimeError):
        mgr.open_terminal(q.id)
    with pytest.raises(RuntimeError):
        mgr.open_explorer(p.id)


# ---- 定義と保存形式 --------------------------------------------------------


def test_programs_json_format(tmp_path, env):
    """kind のない旧形式は CLI として読め、保存時には種類に関係しない項目を書かないこと
    (docs/custom-commands.md の programs.json の形式)。
    """
    (tmp_path / "programs.json").write_text(
        json.dumps([{"id": "old", "name": "old", "command": "x"}]), encoding="utf-8"
    )
    m = Manager(tmp_path)
    assert m.get("old").kind == "cli"
    m.create(custom_prog(env[1]))
    saved = json.loads((tmp_path / "programs.json").read_text(encoding="utf-8"))
    assert saved[0]["kind"] == "cli" and "commands" not in saved[0]
    assert saved[1]["kind"] == "custom" and "command" not in saved[1]
    assert saved[1]["commands"]["status"] == env[1]["status"]
    assert [p.kind for p in Manager(tmp_path).list()] == ["cli", "custom"]


@pytest.mark.parametrize(
    "body",
    [
        {"name": "a", "command": "  "},
        {"name": "a", "kind": "custom"},
        {"name": "a", "kind": "custom", "commands": {"start": "x", "stop": "x"}},
        {"name": "a", "kind": "custom", "commands": {"stop": "x", "status": "x"}},
        {"name": "a", "kind": "vm", "command": "x"},
    ],
)
def test_required_commands(body):
    """必須のコマンド(CLI はコマンド、カスタム型は起動・状態)がない定義を
    保存させないこと。
    """
    with pytest.raises(ValidationError):
        ProgramIn(**body)


def test_stop_command_is_optional(mgr, env):
    """停止コマンドなしでも登録でき(ターミナルなどから手動で止める運用)、
    起動と状態の確認は通常どおり使えること。
    """
    flag, cmds = env
    p = mgr.create(custom_prog(cmds, stop=""))
    assert mgr.get(p.id).commands.stop == ""
    mgr.start(p.id)
    assert wait_idle(mgr, p.id)["state"] == "running"
    # 外から止められても、状態に反映される
    flag.unlink()
    mgr.check_status(p.id)
    assert mgr.status(p.id)["state"] == "stopped"


def test_stop_without_command_is_refused(mgr, env):
    """停止コマンド未設定の項目で、停止の操作が(UI を介さない API 呼び出しでも)
    何も実行せずに、理由の分かるエラーになること。
    """
    flag, cmds = env
    flag.touch()
    p = mgr.create(custom_prog(cmds, stop=""))
    with pytest.raises(RuntimeError, match="停止コマンド"):
        mgr.stop(p.id)
    assert not mgr.status(p.id)["busy"] and not mgr.status(p.id)["error"]
    assert flag.exists()


def test_restart_needs_restart_or_stop_command(mgr, env):
    """再起動は、再起動コマンドか、その代わりになる停止コマンド(停止 → 起動)の
    どちらかがあるときだけ受け付けること。
    """
    flag, cmds = env
    flag.touch()
    neither = mgr.create(custom_prog(cmds, stop=""))
    with pytest.raises(RuntimeError, match="再起動"):
        mgr.restart(neither.id)

    # 停止コマンドがなくても、再起動コマンドがあれば再起動できる
    only_restart = mgr.create(
        custom_prog(cmds, stop="", restart=pyc("print('restarted')"))
    )
    mgr.restart(only_restart.id)
    wait_idle(mgr, only_restart.id)
    assert "restarted" in mgr.read_log(only_restart.id)


def test_kind_change_rejected_while_running(mgr, env):
    """実行中の CLI の種類を変えて、管理できないプロセスが残るのを防ぐ。"""
    p = mgr.create(prog(SLEEPER))
    mgr.start(p.id)
    with pytest.raises(RuntimeError):
        mgr.update(p.id, custom_prog(env[1]))
    mgr.stop(p.id)
    assert mgr.update(p.id, custom_prog(env[1])).kind == "custom"
