import pytest
from conftest import SLEEPER
from fastapi.testclient import TestClient

from noct_lunch.app import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NOCT_LUNCH_HOME", str(tmp_path))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


def test_index(client):
    """UI の HTML が配信されること(static の配置ミスを検出する)。"""
    r = client.get("/")
    assert r.status_code == 200 and "noct-lunch" in r.text


def test_rejects_foreign_host_and_origin(client):
    """任意のコマンドを実行できるため、DNS rebinding と CSRF の対策が外れていないこと。"""
    assert (
        client.get("/api/programs", headers={"Host": "evil.example"}).status_code == 403
    )
    r = client.post(
        "/api/programs",
        headers={"Origin": "http://evil.example"},
        json={"name": "x", "command": "x"},
    )
    assert r.status_code == 403
    assert (
        client.get(
            "/api/programs", headers={"Origin": "http://localhost:8765"}
        ).status_code
        == 200
    )


def test_validation(client):
    """不正な入力や存在しない id が、500 ではなく適切なエラーになること。"""
    assert (
        client.post("/api/programs", json={"name": "", "command": "x"}).status_code
        == 422
    )
    assert client.post("/api/programs/nope/start").status_code == 404


def test_lifecycle_via_api(client):
    """UI が使う一連の操作が API 経由でつながって動き、
    状態に応じたステータスコードを返すこと。
    """
    p = client.post(
        "/api/programs", json={"name": "s", "command": SLEEPER, "stop_timeout": 0.5}
    ).json()
    assert p["state"] == "stopped"

    assert client.post(f"/api/programs/{p['id']}/start").json()["state"] == "running"
    assert client.post(f"/api/programs/{p['id']}/start").status_code == 409
    assert client.post(f"/api/programs/{p['id']}/stop").json()["state"] == "stopped"

    r = client.put(f"/api/programs/{p['id']}", json={"name": "s2", "command": SLEEPER})
    assert r.json()["name"] == "s2"
    assert "===== start" in client.get(f"/api/programs/{p['id']}/log").text

    assert client.delete(f"/api/programs/{p['id']}").status_code == 204
    assert client.get("/api/programs").json() == []


def test_reorder_via_api(client):
    """並び替え API が反映されること。
    パス order が pid と解釈されるルート定義順の誤りも検出する。
    """
    ids = [
        client.post("/api/programs", json={"name": n, "command": "x"}).json()["id"]
        for n in "abc"
    ]
    r = client.put("/api/programs/order", json={"ids": [ids[2], ids[0], ids[1]]})
    assert r.status_code == 200
    assert [p["name"] for p in r.json()] == ["c", "a", "b"]
    got = client.get("/api/programs").json()
    assert [(p["name"], p["order"]) for p in got] == [("c", 0), ("a", 1), ("b", 2)]

    # 編集しても位置は変わらない
    client.put(f"/api/programs/{ids[0]}", json={"name": "a2", "command": "x"})
    assert [p["name"] for p in client.get("/api/programs").json()] == ["c", "a2", "b"]

    # 不正な本文は 422、未知 id は無視
    assert client.put("/api/programs/order", json={"ids": "x"}).status_code == 422
    assert client.put("/api/programs/order", json={"ids": ["zzz"]}).status_code == 200


def test_bad_command_reports_400(client):
    """起動できないコマンドの失敗が、500 ではなく
    原因の分かるエラーとして UI に返ること。
    """
    p = client.post(
        "/api/programs", json={"name": "b", "command": "no-such-exe-xyz"}
    ).json()
    assert client.post(f"/api/programs/{p['id']}/start").status_code == 400
