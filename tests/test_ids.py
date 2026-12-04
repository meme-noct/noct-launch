"""利用者が決める id(書式・重複・登録後の変更)のテスト。"""

import json

import pytest
from conftest import EXIT0, SLEEPER, prog, wait_until
from fastapi.testclient import TestClient
from pydantic import ValidationError

from noct_launch.app import TOKEN, app
from noct_launch.manager import Manager


@pytest.mark.parametrize(
    "good", ["a", "web_api-2", "_x", "0", "a" * 32, "con1", "com10"]
)
def test_valid_ids(good):
    """ログのファイル名として問題のない id は、通常どおり登録できること。"""
    assert prog(SLEEPER, id=good).id == good


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "Api",  # 大文字(Windows ではファイル名の大文字小文字が区別されず、ログが混ざる)
        "a.b",
        "a/b",
        "a b",
        "あ",
        "-a",  # コマンドのオプションと紛らわしい
        "a" * 33,
        # Windows の予約デバイス名(拡張子を付けてもファイル名にできない)
        "con",
        "nul",
        "prn",
        "aux",
        "com1",
        "lpt9",
        "com0",
        # PUT /api/programs/order(並べ替え)と重なり、編集できなくなる
        "order",
    ],
)
def test_invalid_ids_rejected(bad):
    """ログのファイル名や API のパスにしたときに壊れる id を、登録時に弾くこと。"""
    with pytest.raises(ValidationError):
        prog(SLEEPER, id=bad)


def test_duplicate_id_rejected(tmp_path):
    """同じ id の項目ができてログや状態が混ざるのを防ぐ。手で書かれた大文字の id とも、
    大文字小文字を無視して重複を判定すること(Windows のファイル名と同じ扱い)。
    """
    (tmp_path / "programs.json").write_text(
        json.dumps([{"id": "Web", "name": "w", "command": "x"}]), encoding="utf-8"
    )
    m = Manager(tmp_path)
    with pytest.raises(RuntimeError, match="既に使われて"):
        m.create(prog(SLEEPER, id="web"))
    m.create(prog(SLEEPER, id="api"))
    with pytest.raises(RuntimeError, match="既に使われて"):
        m.create(prog(SLEEPER, id="api"))
    assert [p.id for p in m.list()] == ["Web", "api"]


def test_load_keeps_existing_ids(tmp_path):
    """書式の制約を入れる前の programs.json(自動生成の id や手で書いた id)が、
    そのまま読めて操作できること(既存の利用者の設定を壊さない)。
    """
    (tmp_path / "programs.json").write_text(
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
    """停止中の項目の id を変えても、過去のログ・表示順・終了状態が新しい id に
    引き継がれ、ランチャーを起動し直しても新しい id のままであること。
    """
    m = Manager(tmp_path)
    a = m.create(prog(EXIT0, id="aaa", name="a"))
    m.create(prog(SLEEPER, id="bbb", name="b"))
    m.start(a.id)
    wait_until(lambda: m.status(a.id)["state"] == "exited")

    m.update("aaa", prog(EXIT0, id="new-a", name="a"))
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
    再接続の記録とも食い違う。実行中は何も変えずに拒否すること。
    """
    p = mgr.create(prog(SLEEPER, id="run", name="r"))
    mgr.start(p.id)
    with pytest.raises(RuntimeError, match="停止してから"):
        mgr.update(p.id, prog(SLEEPER, id="run2", name="changed"))
    assert mgr.get("run").name == "r"
    assert mgr.status("run")["state"] == "running"
    assert all(f.name.startswith("run.") for f in mgr.logs.dir.iterdir())
    mgr.stop(p.id)
    assert mgr.update(p.id, prog(SLEEPER, id="run2", name="r")).id == "run2"


def test_rename_to_duplicate_rejected(mgr):
    """id の変更で別の項目と重なるのを防ぐ。大文字小文字だけの違いも重複とみなす。"""
    mgr.create(prog(SLEEPER, id="one"))
    mgr.create(prog(SLEEPER, id="two"))
    with pytest.raises(RuntimeError, match="既に使われて"):
        mgr.update("two", prog(SLEEPER, id="one"))
    assert [p.id for p in mgr.list()] == ["one", "two"]


def test_ids_via_api(tmp_path, monkeypatch):
    """UI が使う API で、id の誤りが原因の分かるエラー(書式は 422、重複は 409)になり、
    id を変えたときは新しい id の項目が返ること。
    """
    monkeypatch.setenv("NOCT_LAUNCH_HOME", str(tmp_path))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        c.get(f"/?token={TOKEN}")
        body = {"name": "x", "command": "x"}
        assert c.post("/api/programs", json=body).status_code == 422  # id は必須
        r = c.post("/api/programs", json={**body, "id": "Bad"})
        assert r.status_code == 422 and "小文字" in r.text
        assert c.post("/api/programs", json={**body, "id": "x"}).status_code == 201
        assert c.post("/api/programs", json={**body, "id": "x"}).status_code == 409
        r = c.put("/api/programs/x", json={**body, "id": "y"})
        assert r.status_code == 200 and r.json()["id"] == "y"
        assert c.post("/api/programs/x/start").status_code == 404
