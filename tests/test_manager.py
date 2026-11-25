import os
import sys
import time
from pathlib import Path

import psutil
import pytest
from conftest import EXIT0, EXIT3, PY, SLEEPER, TREE, prog, wait_until

from noct_lunch.manager import Manager, default_cwd


def test_crud_persists(tmp_path):
    m = Manager(tmp_path)
    p = m.create(prog(SLEEPER, name="a", env={"K": "V"}))
    m.update(p.id, prog(SLEEPER, name="b"))
    assert [x.name for x in Manager(tmp_path).list()] == ["b"]

    m.delete(p.id)
    assert Manager(tmp_path).list() == []
    with pytest.raises(KeyError):
        m.get(p.id)


def test_start_stop(mgr):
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
    p = mgr.create(prog(cmd))
    mgr.start(p.id)
    st = wait_until(lambda: (s := mgr.status(p.id))["state"] != "running" and s)
    assert st == {"state": state, "exit_code": code}


def test_log_captures_output_and_env(mgr):
    cmd = EXIT0.replace("print('bye')", "import os; print('v=' + os.environ['NL_X'])")
    p = mgr.create(prog(cmd, env={"NL_X": "42"}))
    mgr.start(p.id)
    wait_until(lambda: "v=42" in mgr.read_log(p.id))
    assert "===== start" in mgr.read_log(p.id)


def test_sampling(mgr):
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
    log = _cwd_of_started(mgr, None)
    assert f"cwd={Path(sys.executable).parent}" in log


def test_explicit_cwd_wins(mgr, tmp_path):
    d = tmp_path / "w"
    d.mkdir()
    log = _cwd_of_started(mgr, None, cwd=str(d))
    assert f"cwd={d}" in log


def test_default_cwd_helper(tmp_path):
    assert default_cwd(f'"{sys.executable}" -x') == str(Path(sys.executable).parent)
    assert default_cwd("python x.py") is None
    assert default_cwd(str(tmp_path / "nope" / "a.exe")) is None


def test_log_decodes_mixed_utf8_and_oem(mgr):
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
    p = mgr.create(prog(EXIT0))
    mgr.log_path(p.id).write_bytes(
        b"\x1b[32m[INFO]\x1b[0m setup plugin\n\x1b]0;title\x07plain\n"
    )
    assert mgr.read_log(p.id) == "[INFO] setup plugin\nplain\n"
