"""UnitManager(core/manager.py)のテスト: 保存と並び順、グループ、削除、id・種類の変更。

CLI 型の起動・停止・計測・再接続は test_cli_unit.py。
"""

import json
import re

import psutil
import pytest
from helpers import (
    EXIT0,
    SLEEPER,
    custom_unit,
    unit,
    wait_until,
    write_text,
)

from noct_launch.core.manager import STALE_LIST, UnitManager
from noct_launch.core.paths import DataPaths

# 文言を変えてもテストが追従するように、定数そのものと照合する
STALE = re.escape(STALE_LIST)

# ---- 保存と並び順 ------------------------------------------------------------


def test_crud_persists(tmp_path):
    """登録・編集・削除がファイルに保存され、
    ランチャーを起動し直しても反映されていること。
    """
    m = UnitManager(tmp_path)
    p = m.create(unit(SLEEPER, name="a"))
    m.update(p.id, unit(SLEEPER, name="b", id=p.id))
    assert [x.name for x in UnitManager(tmp_path).list()] == ["b"]

    m.delete(p.id)
    assert UnitManager(tmp_path).list() == []
    with pytest.raises(KeyError):
        m.get(p.id)


def _names(home) -> list[str]:
    return [p.name for p in UnitManager(home).list()]


def test_new_units_get_sequential_order(tmp_path):
    """表示順が常に 0 始まりの連番に保たれ、削除で欠番が残らないこと。"""
    m = UnitManager(tmp_path)
    for n in "abc":
        m.create(unit(SLEEPER, name=n))
    assert [p.order for p in m.list()] == [0, 1, 2]
    m.delete(m.list()[0].id)  # 欠番ができても詰め直される
    assert [(p.name, p.order) for p in m.list()] == [("b", 0), ("c", 1)]


def test_update_keeps_position(tmp_path):
    """編集しただけでアプリが一覧の別の位置へ移動しないこと。"""
    m = UnitManager(tmp_path)
    a, b = m.create(unit(SLEEPER, name="a")), m.create(unit(SLEEPER, name="b"))
    m.update(a.id, unit(SLEEPER, name="a2", id=a.id))
    assert _names(tmp_path) == ["a2", "b"]
    assert m.get(a.id).order == 0 and m.get(b.id).order == 1


def test_reorder_persists(tmp_path):
    """並び替えた結果が保存され、再起動後も同じ順で表示されること。"""
    m = UnitManager(tmp_path)
    ids = [m.create(unit(SLEEPER, name=n)).id for n in "abc"]
    m.reorder([ids[2], ids[0], ids[1]])
    assert [p.order for p in m.list()] == [0, 1, 2]
    assert _names(tmp_path) == ["c", "a", "b"]


@pytest.mark.parametrize(
    "make_ids",
    [
        lambda a, b, c: [c, a],  # 足りない(別のタブで追加された)
        lambda a, b, c: [c, a, b, "nope"],  # 余分(別のタブで削除・改名された)
        lambda a, b, c: [c, a, a],  # 重複
        lambda a, b, c: [],
    ],
)
def test_reorder_rejects_stale_ids(tmp_path, make_ids):
    """画面の古い一覧から作られた id 列は、推測で補って並べ替えず、エラーにして
    何も変えないこと(食い違いを黙って吸収すると、意図しない並びが保存されるため)。
    """
    m = UnitManager(tmp_path)
    ids = [m.create(unit(SLEEPER, name=n)).id for n in "abc"]
    with pytest.raises(RuntimeError, match=STALE):
        m.reorder(make_ids(*ids))
    assert _names(tmp_path) == ["a", "b", "c"]


def _write_raw(home, entries: list[dict]) -> None:
    import json

    write_text(DataPaths(home).units_file, json.dumps(entries), encoding="utf-8")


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

    m = UnitManager(tmp_path)  # 例外にならない
    assert [p.name for p in m.list()] == expected
    assert [p.order for p in m.list()] == [0, 1, 2]
    # 保存し直すと連番で書き出される
    m.reorder([p.id for p in m.list()])
    import json

    saved = json.loads(DataPaths(tmp_path).units_file.read_text(encoding="utf-8"))
    assert [d["order"] for d in saved] == [0, 1, 2]
    assert _names(tmp_path) == expected


# ---- グループ ----------------------------------------------------------------


def _groups_json(home) -> list:
    return json.loads(DataPaths(home).groups_file.read_text(encoding="utf-8"))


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
    m = UnitManager(tmp_path)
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
        write_text(DataPaths(tmp_path).groups_file, text, encoding="utf-8")
    assert UnitManager(tmp_path).groups() == expected


def test_group_order_and_empty_groups_persist(tmp_path):
    """空のグループとグループの並び順が保存され、ランチャーを起動し直しても残ること。
    ユニットを削除してグループが空になっても、グループは消えないこと。
    """
    m = UnitManager(tmp_path)
    m.add_group("dev")
    m.add_group("ops")
    p = m.create(unit(SLEEPER, group="dev"))
    m.reorder_groups(["ops", "dev", "Default"])
    m.delete(p.id)
    assert _groups_json(tmp_path) == ["ops", "dev", "Default"]
    assert UnitManager(tmp_path).groups() == ["ops", "dev", "Default"]


@pytest.mark.parametrize(
    "names",
    [
        ["b", "Default"],  # 足りない
        ["b", "Default", "a", "nope"],  # 余分
        ["b", "b", "Default"],  # 重複(数は合っていても)
    ],
)
def test_reorder_groups_rejects_stale_names(tmp_path, names):
    """画面の古い一覧から作られた名前の列は、エラーにして何も変えないこと
    (ユニットの並べ替えと同じ規則)。
    """
    m = UnitManager(tmp_path)
    for g in ("a", "b"):
        m.add_group(g)
    with pytest.raises(RuntimeError, match=STALE):
        m.reorder_groups(names)
    assert _groups_json(tmp_path) == ["Default", "a", "b"]


def test_add_group_rejects_duplicate(tmp_path):
    """同じ名前のグループを2つ作れないこと(Default も含む)。"""
    m = UnitManager(tmp_path)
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
    m = UnitManager(tmp_path)
    m.add_group("dev")
    m.add_group("ops")
    a = m.create(unit(SLEEPER, group="dev"))
    b = m.create(unit(SLEEPER, group="ops"))
    m.rename_group("dev", "開発")
    m2 = UnitManager(tmp_path)
    assert m2.groups() == ["Default", "開発", "ops"]
    assert m2.get(a.id).group == "開発" and m2.get(b.id).group == "ops"


def test_rename_group_rejects_duplicate_and_default(tmp_path):
    """既にある名前への変更は、統合せずにエラーにして何も変えないこと。
    Default(グループが未設定のユニットの受け皿)の名前は変えられず、未知のグループは KeyError。
    """
    m = UnitManager(tmp_path)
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
    m = UnitManager(tmp_path)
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
    assert UnitManager(tmp_path).groups() == ["Default", "dev"]


def test_reorder_moves_program_to_other_group(tmp_path):
    """ドラッグでの移動のように、並べ替えと同時に所属するグループを変えられること。"""
    m = UnitManager(tmp_path)
    m.add_group("dev")
    a, b, c = (m.create(unit(SLEEPER, name=n)).id for n in "abc")
    m.reorder([c, a, b], {a: "dev"})
    m2 = UnitManager(tmp_path)
    assert [(p.name, p.group) for p in m2.list()] == [
        ("c", "Default"),
        ("a", "dev"),
        ("b", "Default"),
    ]
    assert m2.groups() == ["Default", "dev"]


def test_reorder_rejects_move_to_stale_unit_or_group(tmp_path):
    """移す先のグループ・移すユニットが今は無い(別のタブで削除・改名された)場合は、
    グループを作り直したりせず、エラーにして何も変えないこと。
    """
    m = UnitManager(tmp_path)
    a, b = (m.create(unit(SLEEPER, name=n)).id for n in "ab")
    for groups in ({a: "gone"}, {"nope": "Default"}):
        with pytest.raises(RuntimeError, match=STALE):
            m.reorder([b, a], groups)
    assert _names(tmp_path) == ["a", "b"]
    assert m.groups() == ["Default"]


def test_create_and_update_add_new_group(tmp_path):
    """ユニットの追加・編集で一覧に無いグループを指定しても(API を直接呼んだ場合など)、
    グループの一覧と食い違わないこと。
    """
    m = UnitManager(tmp_path)
    p = m.create(unit(SLEEPER, group="x"))
    m.update(p.id, unit(SLEEPER, id=p.id, group="y"))
    assert m.get(p.id).group == "y"
    assert _groups_json(tmp_path) == ["Default", "x", "y"]


# ---- 削除 --------------------------------------------------------------------


def test_delete_stops_running(mgr):
    """実行中のアプリを削除しても、管理できないプロセスが残らないこと。"""
    p = mgr.create(unit(SLEEPER))
    mgr.start(p.id)
    pid = mgr.status(p.id)["pid"]
    mgr.delete(p.id)
    assert not psutil.pid_exists(pid)


# ---- id の重複・変更と種類の変更 ------------------------------------------


def test_duplicate_id_rejected(tmp_path):
    """同じ id のユニットができてログや状態が混ざるのを防ぐ。手で書かれた大文字の id とも、
    大文字小文字を無視して重複を判定すること(Windows のファイル名と同じ扱い)。
    """
    write_text(
        DataPaths(tmp_path).units_file,
        json.dumps([{"id": "Web", "name": "w", "command": "x"}]),
        encoding="utf-8",
    )
    m = UnitManager(tmp_path)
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
    write_text(DataPaths(tmp_path).units_file, text, encoding="utf-8-sig")
    m = UnitManager(tmp_path)
    assert [(p.id, p.name) for p in m.list()] == [("web", "ウェブ")]


def test_load_keeps_existing_ids(tmp_path):
    """書式の制約を入れる前の units.json(自動生成の id や手で書いた id)が、
    そのまま読めて操作できること(既存の利用者の設定を壊さない)。
    """
    write_text(
        DataPaths(tmp_path).units_file,
        json.dumps(
            [
                {"id": "a1b2c3d4", "name": "old", "command": EXIT0},
                {"id": "Hand.Written", "name": "hand", "command": EXIT0},
            ]
        ),
        encoding="utf-8",
    )
    m = UnitManager(tmp_path)
    assert [p.id for p in m.list()] == ["a1b2c3d4", "Hand.Written"]
    m.start("Hand.Written")
    wait_until(lambda: m.status("Hand.Written")["state"] == "exited")
    assert "bye" in m.read_log("Hand.Written")


def test_rename_moves_logs_and_state(tmp_path):
    """停止中のユニットの id を変えても、過去のログ・表示順・終了状態が新しい id に
    引き継がれ、ランチャーを起動し直しても新しい id のままであること。
    """
    m = UnitManager(tmp_path)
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
    logs = [p.name for p in DataPaths(tmp_path).unit_logs_dir.iterdir()]
    assert logs and all(n.startswith("new-a.") for n in logs)
    assert [p.id for p in UnitManager(tmp_path).list()] == ["new-a", "bbb"]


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
