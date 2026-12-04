"""カスタム型の操作・状態・統計のモニタ(custom/controller.py)のテスト。"""

import time
from dataclasses import replace

import psutil
import pytest
from helpers import PY, STATS_OK, custom_prog, pyc, wait_idle, wait_until

from noct_launch.core import manager
from noct_launch.core.manager import Manager
from noct_launch.core.models import Commands, ProgramIn


def test_status_follows_exit_code(mgr, env):
    """状態コマンドの終了コードで実行中・停止を判定し、出力1行目を詳しい状態として出すこと
    (docs/custom-commands.md の取り決め)。
    """
    flag, cmds = env
    p = mgr.create(custom_prog(cmds))
    mgr.custom.check_status(p.id)
    st = mgr.status(p.id)
    assert (st["state"], st["detail"], st["busy"], st["error"]) == (
        "stopped",
        "Off",
        False,
        "",
    )
    flag.touch()
    mgr.custom.check_status(p.id)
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
    mgr.custom.settings = replace(mgr.custom.settings, check_timeout=0.5)
    pidfile = repr(str(tmp_path / "pid.txt"))
    hang = pyc(
        f"import os,time; open({pidfile},'w').write(str(os.getpid())); time.sleep(60)"
    )
    p = mgr.create(custom_prog({"start": "x", "stop": "x", "status": hang}))
    mgr.custom.check_status(p.id)
    assert mgr.status(p.id)["state"] == "unknown"
    child = int((tmp_path / "pid.txt").read_text())
    wait_until(lambda: not psutil.pid_exists(child), timeout=5)


def test_status_check_does_not_overlap(mgr, env):
    """前回の状態コマンドが終わる前に次を起動しないこと(遅いコマンドが溜まらないように)。"""
    p = mgr.create(custom_prog(env[1]))
    st = mgr.custom.state(p.id)
    st.busy.add("status")  # 前回の実行がまだ終わっていない
    mgr.custom.check_status(p.id)
    assert st.state is None  # 実行されていない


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
    mgr.custom.settings = replace(mgr.custom.settings, transition_timeout=1.0)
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


def test_stats_are_parsed_when_monitoring(mgr, env):
    """モニタが有効なら、統計コマンドの出力から CPU・メモリを表示できること
    (docker stats の単位付きの出力をそのまま使えること)。
    """
    flag, cmds = env
    flag.touch()
    p = mgr.create(custom_prog(cmds, stats=pyc(STATS_OK)))
    mgr.set_monitor(p.id, True)
    wait_until(lambda: mgr.status(p.id).get("cpu") is not None)
    st = mgr.status(p.id)
    assert st["cpu"] == 12.5 and st["mem"] == int(1.5 * 2**30)
    assert st["cpu_hist"][0] == 12.5 and st["monitor"] is True


def _fresh(mgr, p, **kw):
    """登録直後の「ランチャーの起動直後」扱いを終わらせ、モニタの自動切り替えを単独で試す。"""
    st = mgr.custom.state(p.id)
    st.startup_until = 0.0
    for k, v in kw.items():
        setattr(st, k, v)
    return st


def test_monitor_is_off_by_default(mgr, env):
    """統計を黙って取り続けない: 起動直後の時間が過ぎたあとに実行中を見つけても、
    利用者が有効にするまでは、統計コマンドを実行せず表示もしないこと。
    """
    flag, cmds = env
    flag.touch()
    p = mgr.create(custom_prog(cmds, stats=pyc(STATS_OK)))
    _fresh(mgr, p)
    mgr.custom.check_status(p.id)
    st = mgr.status(p.id)
    assert st["state"] == "running" and st["monitor"] is False and "cpu" not in st


def test_monitor_turns_on_when_running_at_startup(mgr, env):
    """ランチャーの起動直後に実行中だった環境の統計を、自動で表示し始めること
    (起動のたびに手でチェックを入れ直さなくてよい)。
    """
    flag, cmds = env
    flag.touch()
    p = mgr.create(custom_prog(cmds, stats=pyc(STATS_OK)))
    mgr.custom.check_status(p.id)  # 登録直後 = 起動直後の時間内
    assert mgr.status(p.id)["monitor"] is True
    assert mgr.status(p.id)["cpu"] == 12.5


def test_monitor_turns_on_after_start(mgr, env):
    """利用者が起動したあと、統計が取れ始めたら自動で表示し始めること。"""
    _, cmds = env
    p = mgr.create(custom_prog(cmds, stats=pyc(STATS_OK)))
    _fresh(mgr, p)
    mgr.start(p.id)
    wait_idle(mgr, p.id)
    # 操作のスレッドが統計を取り終えるのを待つ(重ねては実行されないため、ここでは呼ばない)
    wait_until(lambda: mgr.status(p.id)["monitor"])


def test_monitor_turns_off_after_continuous_failure(mgr, env):
    """統計が取れない状態が一定時間続いたら自動で外れ、
    止まった環境に対して統計コマンドを実行し続けないこと。
    一度取れ損ねただけでは外れないこと。
    """
    mgr.custom.settings = replace(mgr.custom.settings, transition_timeout=0.5)
    flag, cmds = env
    flag.touch()
    p = mgr.create(custom_prog(cmds, stats=pyc("import sys; sys.exit(1)")))
    _fresh(mgr, p, monitor=True)
    mgr.custom.check_status(p.id)
    assert mgr.status(p.id)["monitor"] is True  # まだ外さない
    time.sleep(0.6)
    mgr.custom.check_status(p.id)
    assert mgr.status(p.id)["monitor"] is False


def test_monitor_turns_off_right_after_stop(mgr, env):
    """利用者が停止したあとは、統計が取れなくなった時点で待たずに外れること
    (止めたのに、しばらくモニタが有効のままにならない)。
    """
    flag, cmds = env
    flag.touch()
    p = mgr.create(custom_prog(cmds, stats=pyc(STATS_OK)))
    _fresh(mgr, p, monitor=True)
    mgr.stop(p.id)
    wait_idle(mgr, p.id)
    assert mgr.status(p.id)["monitor"] is False


def test_stopped_environment_does_not_count_as_stats(mgr, env):
    """止まっているのに統計コマンドが成功する(止まったコンテナでも docker stats は
    0 を返す)環境で、モニタが有効にならないこと。
    """
    _, cmds = env  # フラグなし = 停止
    p = mgr.create(custom_prog(cmds, stats=pyc(STATS_OK)))
    _fresh(mgr, p, arm_until=time.monotonic() + 30)
    mgr.custom.check_status(p.id)
    assert mgr.status(p.id)["monitor"] is False


def test_monitor_toggle_requires_stats_command(mgr, env):
    """統計コマンドのない項目のモニタを切り替える操作を、拒否すること。"""
    p = mgr.create(custom_prog(env[1]))
    with pytest.raises(RuntimeError, match="統計コマンド"):
        mgr.set_monitor(p.id, True)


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
    mgr.custom.check_status(p.id)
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


def test_start_without_command_is_refused(mgr, env):
    """起動コマンド未設定の項目で、起動の操作が何も実行されずに、
    理由の分かるエラーになること(手動で起動する運用)。
    """
    _, cmds = env
    p = mgr.create(custom_prog(cmds, start=""))
    with pytest.raises(RuntimeError, match="起動コマンド"):
        mgr.start(p.id)


@pytest.mark.parametrize(
    "start, stop, restart, ok",
    [
        ("s", "s", "", True),  # 起動と停止の両方 → 停止 → 起動
        ("", "", "r", True),  # 再起動コマンドだけ
        ("s", "", "", False),
        ("", "s", "", False),
        ("", "", "", False),
    ],
)
def test_restart_availability(mgr, start, stop, restart, ok):
    """再起動できるのは、再起動コマンドがあるか、起動と停止の両方があるときだけであること
    (片方だけでは「停止 → 起動」を組めない)。
    """
    p = mgr.create(
        ProgramIn(
            id="r",
            name="r",
            kind="custom",
            commands=Commands(start=start, stop=stop, restart=restart, terminal="t"),
        )
    )
    if ok:
        mgr.restart(p.id)
        wait_idle(mgr, p.id)
    else:
        with pytest.raises(RuntimeError):
            mgr.restart(p.id)


def test_no_status_command_hides_badge_state(mgr, env):
    """状態コマンドがない項目では、「不明」などと表示せず、
    操作を実行している間だけ「起動中」と出て、終わったら元に戻ること
    (状態を確かめられないので、「起動中」を延々と続けない)。
    """
    flag, cmds = env
    slow = pyc(f"import time; time.sleep(0.5); open({str(flag)!r},'w').close()")
    p = mgr.create(custom_prog(cmds, status="", start=slow))
    assert mgr.status(p.id)["state"] == "none"
    mgr.start(p.id)
    assert mgr.status(p.id)["state"] == "starting"
    st = wait_until(lambda: (s := mgr.status(p.id))["busy"] is False and s)
    assert st["state"] == "none" and not st["error"] and st["detail"] == ""


def test_restart_without_status_skips_stop_confirmation(mgr, env):
    """状態コマンドがなくて停止を確かめられなくても、再起動(停止 → 起動)が
    止まらずに最後まで実行されること。
    """
    flag, cmds = env
    flag.touch()
    p = mgr.create(custom_prog(cmds, status=""))
    mgr.restart(p.id)
    st = wait_idle(mgr, p.id)
    assert not st["error"] and flag.exists()
    log = mgr.read_log(p.id)
    assert log.index("===== stop") < log.index("===== start")


def test_monitor_without_status_is_manual(mgr, env):
    """状態コマンドがなく統計コマンドだけの項目(監視だけの用途)でも、
    手でチェックを入れれば統計が表示されること。
    """
    p = mgr.create(
        ProgramIn(
            id="m", name="m", kind="custom", commands=Commands(stats=pyc(STATS_OK))
        )
    )
    assert mgr.status(p.id)["state"] == "none"
    mgr.set_monitor(p.id, True)
    st = wait_until(lambda: (s := mgr.status(p.id)).get("cpu") is not None and s)
    assert st["cpu"] == 12.5


def test_rename_custom_rejected_while_running(mgr, env):
    """カスタム型でも、状態コマンドで実行中と分かっている間は id を変えさせないこと。
    停止していれば変更でき、状態や操作の記録も引き継がれること。
    """
    _, cmds = env
    p = mgr.create(custom_prog(cmds, id="vm"))
    mgr.start(p.id)
    assert wait_idle(mgr, p.id)["state"] == "running"
    with pytest.raises(RuntimeError, match="停止してから"):
        mgr.update("vm", custom_prog(cmds, id="vm2"))
    mgr.stop(p.id)
    assert wait_idle(mgr, p.id)["state"] == "stopped"
    mgr.update("vm", custom_prog(cmds, id="vm2"))
    assert mgr.status("vm2")["state"] == "stopped"
    assert "===== start" in mgr.read_log("vm2")


def test_rename_custom_allowed_when_state_unknown(mgr, env):
    """状態コマンドがなく実行中かどうかを確かめられない項目は、サーバーでは拒否せず
    変更できること(注意は UI で出す。止められないと何も編集できなくなるため)。
    """
    _, cmds = env
    p = mgr.create(custom_prog(cmds, id="ns", status=""))
    assert mgr.status(p.id)["state"] == "none"
    assert mgr.update("ns", custom_prog(cmds, id="ns2", status="")).id == "ns2"


def test_op_timeout_kills_hung_operation(tmp_path):
    """設定した op_timeout を過ぎた起動コマンドが打ち切られ、
    失敗として一覧に出て、固まったプロセスが残らないこと。
    """
    (tmp_path / "settings.toml").write_text(
        "[custom]\nop_timeout = 0.5\n", encoding="utf-8"
    )
    m = Manager(tmp_path)
    hang = f'{PY} -c "import time; time.sleep(60)"'
    ok = f'{PY} -c "pass"'
    p = m.create(
        ProgramIn(
            id="vm",
            name="vm",
            kind="custom",
            commands=Commands(start=hang, stop=ok, status=ok),
        )
    )
    m.start(p.id)
    st = wait_until(lambda: (s := m.status(p.id))["busy"] is False and s, timeout=10)
    assert "タイムアウト" in st["error"]
    assert "強制終了" in m.read_log(p.id)
