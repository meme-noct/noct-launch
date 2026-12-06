"""Manager(core/manager.py)のテスト: 保存と並び順、CLI の起動・停止・計測、id の変更、再接続。"""

import json
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest
from helpers import (
    BREAKABLE,
    EXIT0,
    EXIT3,
    PY,
    SLEEPER,
    TREE,
    custom_unit,
    pyc,
    unit,
    wait_until,
)

from noct_launch.core import manager
from noct_launch.core.manager import Manager
from noct_launch.core.models import UnitIn

# ---- 保存と並び順 ------------------------------------------------------------


def test_crud_persists(tmp_path):
    """登録・編集・削除がファイルに保存され、
    ランチャーを起動し直しても反映されていること。
    """
    m = Manager(tmp_path)
    p = m.create(unit(SLEEPER, name="a"))
    m.update(p.id, unit(SLEEPER, name="b", id=p.id))
    assert [x.name for x in Manager(tmp_path).list()] == ["b"]

    m.delete(p.id)
    assert Manager(tmp_path).list() == []
    with pytest.raises(KeyError):
        m.get(p.id)


def _names(home) -> list[str]:
    return [p.name for p in Manager(home).list()]


def test_new_units_get_sequential_order(tmp_path):
    """表示順が常に 0 始まりの連番に保たれ、削除で欠番が残らないこと。"""
    m = Manager(tmp_path)
    for n in "abc":
        m.create(unit(SLEEPER, name=n))
    assert [p.order for p in m.list()] == [0, 1, 2]
    m.delete(m.list()[0].id)  # 欠番ができても詰め直される
    assert [(p.name, p.order) for p in m.list()] == [("b", 0), ("c", 1)]


def test_update_keeps_position(tmp_path):
    """編集しただけでアプリが一覧の別の位置へ移動しないこと。"""
    m = Manager(tmp_path)
    a, b = m.create(unit(SLEEPER, name="a")), m.create(unit(SLEEPER, name="b"))
    m.update(a.id, unit(SLEEPER, name="a2", id=a.id))
    assert _names(tmp_path) == ["a2", "b"]
    assert m.get(a.id).order == 0 and m.get(b.id).order == 1


def test_reorder_persists(tmp_path):
    """並び替えた結果が保存され、再起動後も同じ順で表示されること。"""
    m = Manager(tmp_path)
    ids = [m.create(unit(SLEEPER, name=n)).id for n in "abc"]
    m.reorder([ids[2], ids[0], ids[1]])
    assert [p.order for p in m.list()] == [0, 1, 2]
    assert _names(tmp_path) == ["c", "a", "b"]


def test_reorder_ignores_unknown_duplicate_and_missing(tmp_path):
    """画面の一覧が古いなどで不完全な id 列が届いても、
    アプリが消えたり重複したりしないこと。
    """
    m = Manager(tmp_path)
    c = [m.create(unit(SLEEPER, name=n)).id for n in "abc"][2]
    # 未知 id・重複は無視。指定のなかった a, b は元の順で後ろへ
    m.reorder(["nope", c, c])
    assert _names(tmp_path) == ["c", "a", "b"]
    m.reorder([])
    assert _names(tmp_path) == ["c", "a", "b"]


def _write_raw(home, entries: list[dict]) -> None:
    import json

    (home / "units.json").write_text(json.dumps(entries), encoding="utf-8")


def _raw(id: str, **kw) -> dict:
    return {"id": id, "name": id, "command": "x", **kw}


MISSING = object()  # order キー自体が無い


@pytest.mark.parametrize(
    "orders, expected",
    [
        # order フィールドなし(旧形式): ファイル上の順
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
    """旧形式や手編集で order が壊れた units.json でも、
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

    saved = json.loads((tmp_path / "units.json").read_text(encoding="utf-8"))
    assert [d["order"] for d in saved] == [0, 1, 2]
    assert _names(tmp_path) == expected


# ---- グループ ----------------------------------------------------------------


def _groups_json(home) -> list:
    return json.loads((home / "groups.json").read_text(encoding="utf-8"))


def test_old_units_go_to_default_group(tmp_path):
    """group のない(この仕組みを入れる前の)units.json や、手で書いた使えない
    group のユニットが、起動を止めずに Default グループに入ること。
    """
    _write_raw(
        tmp_path,
        [
            _raw("a"),
            _raw("b", group=""),
            _raw("c", group=None),
            _raw("d", group=3),
            _raw("e", group=" 開発 "),
        ],
    )
    m = Manager(tmp_path)
    assert [p.group for p in m.list()] == ["Default"] * 4 + ["開発"]
    assert m.groups() == ["Default", "開発"]


@pytest.mark.parametrize(
    "groups_json, expected",
    [
        # groups.json なし: Default と、ユニットが使っている順
        (None, ["Default", "dev", "ops"]),
        # 並びは groups.json に従い、空のグループも残す。足りないものは末尾へ
        (["ops", "empty"], ["ops", "empty", "Default", "dev"]),
        # 重複・使えない名前・文字列でないものは捨てる
        (["ops", "ops", "", "a\nb", 1, None, " dev "], ["ops", "dev", "Default"]),
        # 壊れている(配列でない・JSON でない)
        ({"x": 1}, ["Default", "dev", "ops"]),
        ("not json", ["Default", "dev", "ops"]),
    ],
)
def test_load_groups_repairs(tmp_path, groups_json, expected):
    """groups.json が無い・壊れている・手で書き換えられた場合も起動でき、
    ユニットが使っているグループと Default が一覧から欠けないこと。
    """
    _write_raw(tmp_path, [_raw("a", group="dev"), _raw("b", group="ops")])
    if groups_json is not None:
        text = groups_json if isinstance(groups_json, str) else json.dumps(groups_json)
        (tmp_path / "groups.json").write_text(text, encoding="utf-8")
    assert Manager(tmp_path).groups() == expected


def test_group_order_and_empty_groups_persist(tmp_path):
    """空のグループとグループの並び順が保存され、ランチャーを起動し直しても残ること。
    ユニットを削除してグループが空になっても、グループは消えないこと。
    """
    m = Manager(tmp_path)
    m.add_group("dev")
    m.add_group("ops")
    p = m.create(unit(SLEEPER, group="dev"))
    m.reorder_groups(["ops", "dev"])
    m.delete(p.id)
    assert _groups_json(tmp_path) == ["ops", "dev", "Default"]
    assert Manager(tmp_path).groups() == ["ops", "dev", "Default"]


def test_reorder_groups_ignores_unknown_duplicate_and_missing(tmp_path):
    """画面の一覧が古いなどで不完全な名前の列が届いても、グループが消えたり
    重複したりしないこと(ユニットの並べ替えと同じ規則)。
    """
    m = Manager(tmp_path)
    for g in ("a", "b"):
        m.add_group(g)
    m.reorder_groups(["nope", "b", "b"])
    assert m.groups() == ["b", "Default", "a"]


def test_add_group_rejects_duplicate(tmp_path):
    """同じ名前のグループを2つ作れないこと(Default も含む)。"""
    m = Manager(tmp_path)
    m.add_group("dev")
    for name in ("dev", " dev ", "Default"):
        with pytest.raises(RuntimeError, match="既にあります"):
            m.add_group(name)
    m.add_group("Dev")  # 大文字小文字は区別する
    assert m.groups() == ["Default", "dev", "Dev"]


def test_rename_group_moves_units(tmp_path):
    """グループの名前を変えると、並び順の位置を保ったまま、所属するユニットも
    新しい名前に付け替わり、起動し直しても残ること。
    """
    m = Manager(tmp_path)
    m.add_group("dev")
    m.add_group("ops")
    a = m.create(unit(SLEEPER, group="dev"))
    b = m.create(unit(SLEEPER, group="ops"))
    m.rename_group("dev", "開発")
    m2 = Manager(tmp_path)
    assert m2.groups() == ["Default", "開発", "ops"]
    assert m2.get(a.id).group == "開発" and m2.get(b.id).group == "ops"


def test_rename_group_rejects_duplicate_and_default(tmp_path):
    """既にある名前への変更は、統合せずにエラーにして何も変えないこと。
    Default(グループが未設定のユニットの受け皿)の名前は変えられず、未知のグループは KeyError。
    """
    m = Manager(tmp_path)
    m.add_group("dev")
    m.add_group("ops")
    p = m.create(unit(SLEEPER, group="dev"))
    for to in ("ops", "Default"):
        with pytest.raises(RuntimeError, match="既にあります"):
            m.rename_group("dev", to)
    with pytest.raises(RuntimeError, match="Default"):
        m.rename_group("Default", "x")
    with pytest.raises(KeyError):
        m.rename_group("nope", "x")
    assert m.groups() == ["Default", "dev", "ops"]
    assert m.get(p.id).group == "dev"
    m.rename_group("dev", "dev")  # 同じ名前は何もしない
    assert m.groups() == ["Default", "dev", "ops"]


def test_delete_group_only_when_empty(tmp_path):
    """ユニットが残っているグループと Default は削除できず、空のグループだけを
    削除できること(グループごとユニットを消してしまう事故を防ぐ)。
    """
    m = Manager(tmp_path)
    m.add_group("dev")
    m.add_group("empty")
    m.create(unit(SLEEPER, group="dev"))
    with pytest.raises(RuntimeError, match="ユニットが残って"):
        m.delete_group("dev")
    with pytest.raises(RuntimeError, match="Default"):
        m.delete_group("Default")
    with pytest.raises(KeyError):
        m.delete_group("nope")
    m.delete_group("empty")
    assert Manager(tmp_path).groups() == ["Default", "dev"]


def test_reorder_moves_program_to_other_group(tmp_path):
    """ドラッグでの移動のように、並べ替えと同時に所属するグループを変えられ、
    一覧に無いグループへ移した場合はグループの一覧にも足されること。
    """
    m = Manager(tmp_path)
    a, b, c = (m.create(unit(SLEEPER, name=n)).id for n in "abc")
    m.reorder([c, a, b], {a: "dev", "nope": "dev"})
    m2 = Manager(tmp_path)
    assert [(p.name, p.group) for p in m2.list()] == [
        ("c", "Default"),
        ("a", "dev"),
        ("b", "Default"),
    ]
    assert m2.groups() == ["Default", "dev"]


def test_create_and_update_add_new_group(tmp_path):
    """ユニットの追加・編集で一覧に無いグループを指定しても(API を直接呼んだ場合など)、
    グループの一覧と食い違わないこと。
    """
    m = Manager(tmp_path)
    p = m.create(unit(SLEEPER, group="x"))
    m.update(p.id, unit(SLEEPER, id=p.id, group="y"))
    assert m.get(p.id).group == "y"
    assert _groups_json(tmp_path) == ["Default", "x", "y"]


# ---- CLI の起動・停止・計測 ----------------------------------------------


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
    monkeypatch.setattr(manager.shutil, "which", lambda _: wt)
    monkeypatch.setattr(manager.subprocess, "Popen", lambda *a, **kw: calls.append(kw))
    monkeypatch.setattr(manager.foreground, "snapshot", lambda *a: set())
    monkeypatch.setattr(manager.foreground, "front_new_window", lambda *a, **kw: None)
    p = mgr.create(unit(pyc("pass")))
    mgr.open_terminal(p.id)
    assert "VIRTUAL_ENV" not in calls[0]["env"]
    assert calls[0]["env"]["PATH"] == own_venv[2]


def test_sampling(mgr):
    """UI に表示するプロセス数・CPU・メモリと履歴が残ること。"""
    p = mgr.create(unit(SLEEPER))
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
    p = mgr.create(unit(SLEEPER))
    mgr.start(p.id)
    pid = mgr.status(p.id)["pid"]
    mgr.delete(p.id)
    assert not psutil.pid_exists(pid)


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
    assert mgr._workdir(mgr.list()[0].id) == str(d)


def test_cwd_kept_only_for_cli(tmp_path):
    """cwd は CLI 型だけが持ち、カスタム型の units.json には混ざらないこと。"""
    cli = UnitIn(id="a", name="a", command="x.exe", cwd=" C:\\w ")
    assert cli.cwd == "C:\\w" and cli.dump()["cwd"] == "C:\\w"
    custom = UnitIn(
        id="b", name="b", kind="custom", cwd="C:\\w", commands={"start": "x"}
    )
    assert "cwd" not in custom.dump()


# ---- id の重複・変更と種類の変更 ------------------------------------------


def test_duplicate_id_rejected(tmp_path):
    """同じ id のユニットができてログや状態が混ざるのを防ぐ。手で書かれた大文字の id とも、
    大文字小文字を無視して重複を判定すること(Windows のファイル名と同じ扱い)。
    """
    (tmp_path / "units.json").write_text(
        json.dumps([{"id": "Web", "name": "w", "command": "x"}]), encoding="utf-8"
    )
    m = Manager(tmp_path)
    with pytest.raises(RuntimeError, match="既に使われて"):
        m.create(unit(SLEEPER, id="web"))
    m.create(unit(SLEEPER, id="api"))
    with pytest.raises(RuntimeError, match="既に使われて"):
        m.create(unit(SLEEPER, id="api"))
    assert [p.id for p in m.list()] == ["Web", "api"]


def test_load_accepts_bom(tmp_path):
    """BOM 付きの UTF-8 で保存された units.json も読めること。
    BOM を付けるエディタで手で編集しただけで、ランチャーが起動しなくなるのを防ぐ。
    """
    text = json.dumps(
        [{"id": "web", "name": "ウェブ", "command": "x"}], ensure_ascii=False
    )
    (tmp_path / "units.json").write_text(text, encoding="utf-8-sig")
    m = Manager(tmp_path)
    assert [(p.id, p.name) for p in m.list()] == [("web", "ウェブ")]


def test_load_keeps_existing_ids(tmp_path):
    """書式の制約を入れる前の units.json(自動生成の id や手で書いた id)が、
    そのまま読めて操作できること(既存の利用者の設定を壊さない)。
    """
    (tmp_path / "units.json").write_text(
        json.dumps(
            [
                {"id": "a1b2c3d4", "name": "old", "command": EXIT0},
                {"id": "Hand.Written", "name": "hand", "command": EXIT0},
            ]
        ),
        encoding="utf-8",
    )
    m = Manager(tmp_path)
    assert [p.id for p in m.list()] == ["a1b2c3d4", "Hand.Written"]
    m.start("Hand.Written")
    wait_until(lambda: m.status("Hand.Written")["state"] == "exited")
    assert "bye" in m.read_log("Hand.Written")


def test_rename_moves_logs_and_state(tmp_path):
    """停止中のユニットの id を変えても、過去のログ・表示順・終了状態が新しい id に
    引き継がれ、ランチャーを起動し直しても新しい id のままであること。
    """
    m = Manager(tmp_path)
    a = m.create(unit(EXIT0, id="aaa", name="a"))
    m.create(unit(SLEEPER, id="bbb", name="b"))
    m.start(a.id)
    wait_until(lambda: m.status(a.id)["state"] == "exited")

    m.update("aaa", unit(EXIT0, id="new-a", name="a"))
    with pytest.raises(KeyError):
        m.get("aaa")
    assert [p.id for p in m.list()] == ["new-a", "bbb"]
    assert m.status("new-a")["state"] == "exited"
    assert "bye" in m.read_log("new-a")
    logs = [p.name for p in (tmp_path / "logs").iterdir()]
    assert logs and all(n.startswith("new-a.") for n in logs)
    assert [p.id for p in Manager(tmp_path).list()] == ["new-a", "bbb"]


def test_rename_rejected_while_running(mgr):
    """実行中の子はログファイルに書き続けているので、id を変えるとログが分かれ、
    実行情報とも食い違う。実行中は何も変えずに拒否すること。
    """
    p = mgr.create(unit(SLEEPER, id="run", name="r"))
    mgr.start(p.id)
    with pytest.raises(RuntimeError, match="停止してから"):
        mgr.update(p.id, unit(SLEEPER, id="run2", name="changed"))
    assert mgr.get("run").name == "r"
    assert mgr.status("run")["state"] == "running"
    assert all(f.name.startswith("run.") for f in mgr.logs.dir.iterdir())
    mgr.stop(p.id)
    assert mgr.update(p.id, unit(SLEEPER, id="run2", name="r")).id == "run2"


def test_rename_to_duplicate_rejected(mgr):
    """id の変更で別のユニットと重なるのを防ぐ。大文字小文字だけの違いも重複とみなす。"""
    mgr.create(unit(SLEEPER, id="one"))
    mgr.create(unit(SLEEPER, id="two"))
    with pytest.raises(RuntimeError, match="既に使われて"):
        mgr.update("two", unit(SLEEPER, id="one"))
    assert [p.id for p in mgr.list()] == ["one", "two"]


def test_kind_change_rejected_while_running(mgr, env):
    """実行中の CLI の種類を変えて、管理できないプロセスが残るのを防ぐ。"""
    p = mgr.create(unit(SLEEPER))
    mgr.start(p.id)
    with pytest.raises(RuntimeError):
        mgr.update(p.id, custom_unit(env[1], id=p.id))
    mgr.stop(p.id)
    assert mgr.update(p.id, custom_unit(env[1], id=p.id)).kind == "custom"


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
        "from noct_launch.core.manager import Manager\n"
        "from noct_launch.core.models import UnitIn\n"
        f"m = Manager(Path({str(home)!r}))\n"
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
    monkeypatch.setattr(manager, "STOP_TIMEOUT", 20)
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
    monkeypatch.setattr(manager, "STOP_TIMEOUT", 20)
    unit_id, child = _start_in_other_launcher(tmp_path, BREAKABLE)
    try:
        assert psutil.pid_exists(child)
        m = Manager(tmp_path)
        st = m.status(unit_id)
        assert st["state"] == "running" and st["pid"] == child
        assert st["uptime"] >= 0
        wait_until(lambda: "ready" in m.read_log(unit_id))

        m.stop(unit_id)
        assert m.status(unit_id)["state"] == "stopped"
        assert "got break" in m.read_log(unit_id)
        assert not psutil.pid_exists(child)
        # 止めたものは次の起動で再接続しない
        assert json.loads((tmp_path / "runs.json").read_text(encoding="utf-8")) == {}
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
        m = Manager(tmp_path)
        assert m.status(unit_id)["state"] == "running"
        flag.touch()
        st = wait_until(lambda: (s := m.status(unit_id))["state"] != "running" and s)
        assert st == {"state": "crashed", "exit_code": 3}
    finally:
        _kill_tree(child)


def _write_runs(home: Path, data) -> None:
    text = data if isinstance(data, str) else json.dumps(data)
    (home / "runs.json").write_text(text, encoding="utf-8")


def test_reattach_rejects_reused_or_dead_pid(tmp_path):
    """実行情報に保存した PID が別のプロセスに使い回されていたり、既に終了していたりする場合に、
    無関係なプロセスを自分のものとして扱わない(停止で殺さない)こと。
    """
    m = Manager(tmp_path)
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

    m2 = Manager(tmp_path)
    assert m2.status(alive)["state"] == "stopped"
    assert m2.status(dead)["state"] == "stopped"
    m2.stop_all()  # 管理下にないので何も起きない
    assert me.is_running()
    assert json.loads((tmp_path / "runs.json").read_text(encoding="utf-8")) == {}


@pytest.mark.parametrize(
    "data",
    ["not json", [1, 2], {"x": "y"}, {"__id__": {"pid": "a"}}, {"__id__": {}}],
)
def test_broken_runs_file_does_not_block_startup(tmp_path, data):
    """実行情報が壊れていても、ランチャーが起動できなくならないこと。"""
    unit_id = Manager(tmp_path).create(unit(SLEEPER)).id
    if isinstance(data, dict) and "__id__" in data:
        data = {unit_id: data["__id__"]}
    _write_runs(tmp_path, data)
    assert Manager(tmp_path).status(unit_id)["state"] == "stopped"
