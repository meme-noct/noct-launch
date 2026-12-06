"""Web API(app.py)のテスト: 認証・Host / Origin のチェック・各エンドポイント。"""

import re

import psutil
import pytest
from fastapi.testclient import TestClient
from helpers import SLEEPER

from noct_launch.app import TOKEN, app


@pytest.fixture
def anon(tmp_path, monkeypatch):
    """トークンを持たない(Cookie のない)クライアント。"""
    monkeypatch.setenv("NOCT_LAUNCH_HOME", str(tmp_path))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


@pytest.fixture
def client(anon):
    """トークン付き URL を開いて Cookie を受け取った後のクライアント。"""
    assert anon.get(f"/?token={TOKEN}").status_code == 200
    return anon


def test_index(client):
    """UI の HTML が配信されること(static の配置ミスを検出する)。"""
    r = client.get("/")
    assert r.status_code == 200 and "noct-launch" in r.text


def test_static_js(client):
    """UI の JS が module script として読み込める形で配信されること。

    Windows の mimetypes 任せだと .js が text/plain になる環境があり、その場合
    ブラウザが module script の読み込みを拒んで UI がまったく動かなくなる。
    index.html が読み込む JS が、すべて配信対象に入っていることも確かめる。
    """
    html = client.get("/").text
    for name in ("main.js", "ui.js"):
        r = client.get(f"/static/{name}")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/javascript")
    assert 'src="/static/main.js"' in html
    # main.js が import する ui.js も(相対パスで)同じ場所にある
    assert "from './ui.js'" in client.get("/static/main.js").text


def test_ui_has_no_inline_scripts(client):
    """UI にインラインのスクリプト・イベントハンドラ属性・javascript: URL がないこと。
    CSP(script-src 'self')の下では動かないので、書いても画面が黙って壊れるだけになる。
    """
    texts = [client.get("/").text] + [
        client.get(f"/static/{n}").text for n in ("main.js", "ui.js")
    ]
    for text in texts:
        assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", text)
        assert not re.search(r"\son[a-z]+\s*=\s*[\"']", text)
        assert not re.search(r"href\s*=\s*[\"']?\s*javascript:", text, re.IGNORECASE)


def test_static_js_rejects_other_files(client):
    """JS の配信口から static 以外のファイル(ソースや data)を読まれないこと。

    Windows ではバックスラッシュ(%5C)もパスの区切りになるため、名前の一覧と照合して防ぐ。
    """
    for name in ("index.html", "..%5Capp.py", "..%5C__init__.py", "nope.js"):
        assert client.get(f"/static/{name}").status_code == 404


def test_requires_token(anon):
    """127.0.0.1 に届く者なら誰でも任意のコマンドを実行できる状態を防ぐため、
    トークンなし・誤ったトークンでは UI も API も使えないこと。
    """
    assert anon.get("/").status_code == 401
    assert anon.get("/static/main.js").status_code == 401
    assert anon.get("/api/programs").status_code == 401
    r = anon.post("/api/programs", json={"id": "x", "name": "x", "command": "x"})
    assert r.status_code == 401
    assert anon.get("/?token=wrong").status_code == 401
    # 非 ASCII のトークンでも 500 にならない
    assert anon.get("/?token=あ").status_code == 401
    anon.cookies.set("noct_launch_token_80", "wrong")
    assert anon.get("/api/programs").status_code == 401


def test_denied_requests_are_logged_without_token(anon, tmp_path):
    """弾いたリクエスト(Host・Origin・クロスサイト・トークンなし/誤り)が denied.log に
    理由つきで残り、URL のクエリに入っていたトークン(誤った値)は書かれないこと。
    不正なアクセスの試行を後から追えるようにしつつ、ログ経由でトークンが漏れないようにする。
    """
    anon.get("/?token=secret-guess")
    anon.get("/api/programs")
    anon.get("/api/programs", headers={"Host": "evil.example"})
    anon.post("/api/programs", headers={"Origin": "http://evil.example"}, json={})
    anon.post("/api/programs", headers={"Sec-Fetch-Site": "cross-site"}, json={})

    text = (tmp_path / "denied.log").read_text(encoding="utf-8")
    assert "secret-guess" not in text and "?token" not in text
    reasons = [ln.split(" ")[2] for ln in text.splitlines()]  # 日付・時刻の次
    assert reasons == ["bad-token", "no-token", "bad-host", "bad-origin", "cross-site"]
    assert 'host="evil.example"' in text
    assert 'origin="http://evil.example"' in text


def test_token_exchanged_for_cookie(anon):
    """トークンを URL に残さず(リダイレクトで消す)、JS から読めず
    他サイト起点のリクエストに付かない Cookie に交換すること。
    """
    r = anon.get(f"/?token={TOKEN}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert anon.get("/api/programs").status_code == 200


def test_rejects_foreign_host_and_origin(client):
    """任意のコマンドを実行できるため、DNS rebinding と CSRF の対策が外れていないこと。"""
    assert (
        client.get("/api/programs", headers={"Host": "evil.example"}).status_code == 403
    )
    r = client.post(
        "/api/programs",
        headers={"Origin": "http://evil.example"},
        json={"id": "x", "name": "x", "command": "x"},
    )
    assert r.status_code == 403
    assert (
        client.get(
            "/api/programs", headers={"Origin": "http://localhost:8765"}
        ).status_code
        == 200
    )


def test_rejects_cross_site_writes(client):
    """Origin を付けない他サイト起点の書き込みでも、任意コマンド登録を許さないこと。
    読み取り・同一オリジン・ヘッダなしのクライアント(curl 等)は妨げない。
    """
    body = {"id": "x", "name": "x", "command": "x"}
    for site in ("cross-site", "same-site"):
        r = client.post("/api/programs", headers={"Sec-Fetch-Site": site}, json=body)
        assert r.status_code == 403
    r = client.get("/api/programs", headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 200
    r = client.post(
        "/api/programs", headers={"Sec-Fetch-Site": "same-origin"}, json=body
    )
    assert r.status_code == 201


def test_security_headers(client):
    """iframe への埋め込み(クリックジャッキング)や MIME スニッフィング、
    Referer 経由の URL 漏れを防ぐヘッダが、正常応答にも拒否応答にも付くこと。
    CSP は、表示した外部由来のテキストにエスケープ漏れがあっても、注入された
    スクリプトを動かさないためのもの(スクリプトは同じオリジンのファイルだけ)。
    """
    for r in (
        client.get("/"),
        client.get("/api/programs", headers={"Host": "evil.example"}),  # 403
        client.get("/?token=wrong"),  # 401
    ):
        h = r.headers
        assert h["x-frame-options"] == "DENY"
        csp = {
            d.strip().split(" ", 1)[0]: d.strip().split(" ", 1)[1]
            for d in h["content-security-policy"].split(";")
        }
        assert csp == {
            "frame-ancestors": "'none'",
            "script-src": "'self'",
            "object-src": "'none'",
            "base-uri": "'none'",
        }
        assert h["x-content-type-options"] == "nosniff"
        assert h["referrer-policy"] == "no-referrer"


def test_validation(client):
    """不正な入力や存在しない id が、500 ではなく適切なエラーになること。"""
    assert (
        client.post(
            "/api/programs", json={"id": "x", "name": "", "command": "x"}
        ).status_code
        == 422
    )
    assert client.post("/api/programs/nope/start").status_code == 404


def test_lifecycle_via_api(client):
    """UI が使う一連の操作が API 経由でつながって動き、
    状態に応じたステータスコードを返すこと。
    """
    p = client.post(
        "/api/programs", json={"id": "s", "name": "s", "command": SLEEPER}
    ).json()
    assert p["state"] == "stopped"

    assert client.post(f"/api/programs/{p['id']}/start").json()["state"] == "running"
    assert client.post(f"/api/programs/{p['id']}/start").status_code == 409
    assert client.post(f"/api/programs/{p['id']}/stop").json()["state"] == "stopped"

    r = client.put(
        f"/api/programs/{p['id']}", json={"id": "s", "name": "s2", "command": SLEEPER}
    )
    assert r.json()["name"] == "s2"
    assert "===== start" in client.get(f"/api/programs/{p['id']}/log").text

    assert client.delete(f"/api/programs/{p['id']}").status_code == 204
    assert client.get("/api/programs").json() == []


def test_operations_are_recorded(client, tmp_path):
    """項目の追加・編集・削除と起動・停止の操作(失敗も)が operations.log に残り、
    記録しない約束の操作(エクスプローラーを開く)は残らないこと。
    後から「いつ誰が何をしたか」を追えるようにしつつ、ログが雑多にならないようにする。
    """
    client.post("/api/programs", json={"id": "s", "name": "s", "command": SLEEPER})
    client.post("/api/programs/s/start")
    client.post("/api/programs/s/start")  # 実行中なので失敗する
    client.post("/api/programs/s/open-explorer")
    client.post("/api/programs/s/stop")
    client.put("/api/programs/s", json={"id": "t", "name": "s", "command": SLEEPER})
    client.delete("/api/programs/t")

    lines = (tmp_path / "operations.log").read_text(encoding="utf-8").splitlines()
    # 日時(日付と時刻)と、末尾の接続元(client=...)を除く
    got = [ln.split(" ", 2)[2].split(" client=")[0] for ln in lines]
    assert all(' ua="' in ln and " client=" in ln for ln in lines)
    assert got == [
        "create s ok cli",
        "start s ok",
        "start s error already running",
        "stop s ok",
        "update s ok -> t",
        "delete t ok",
    ]


def test_reorder_via_api(client):
    """並び替え API が反映されること。
    パス order が pid と解釈されるルート定義順の誤りも検出する。
    """
    ids = [
        client.post("/api/programs", json={"id": n, "name": n, "command": "x"}).json()[
            "id"
        ]
        for n in "abc"
    ]
    r = client.put("/api/programs/order", json={"ids": [ids[2], ids[0], ids[1]]})
    assert r.status_code == 200
    assert [p["name"] for p in r.json()] == ["c", "a", "b"]
    got = client.get("/api/programs").json()
    assert [(p["name"], p["order"]) for p in got] == [("c", 0), ("a", 1), ("b", 2)]

    # 編集しても位置は変わらない
    client.put(
        f"/api/programs/{ids[0]}", json={"id": "a", "name": "a2", "command": "x"}
    )
    assert [p["name"] for p in client.get("/api/programs").json()] == ["c", "a2", "b"]

    # 不正な本文は 422、未知 id は無視
    assert client.put("/api/programs/order", json={"ids": "x"}).status_code == 422
    assert client.put("/api/programs/order", json={"ids": ["zzz"]}).status_code == 200


def test_groups_via_api(client):
    """UI が使うグループの操作(追加・並べ替え・名前変更・削除)が API 経由で動き、
    失敗が原因の分かるエラー(不正な名前は 422、重複・Default・項目が残っているは 409、
    未知のグループは 404)になること。"/" を含む名前も扱えること(本文で受け取るため)。
    """
    assert client.get("/api/groups").json() == ["Default"]
    assert client.post("/api/groups", json={"name": "a/b"}).status_code == 201
    assert client.post("/api/groups", json={"name": "a/b"}).status_code == 409
    assert client.post("/api/groups", json={"name": " "}).status_code == 422
    client.post("/api/programs", json={"id": "x", "name": "x", "command": "x"})

    r = client.put("/api/groups/order", json={"names": ["a/b", "Default"]})
    assert r.json() == ["a/b", "Default"]

    r = client.post("/api/groups/rename", json={"name": "a/b", "new_name": "ops"})
    assert r.status_code == 200 and r.json() == ["ops", "Default"]
    body = {"name": "ops", "new_name": "Default"}
    assert client.post("/api/groups/rename", json=body).status_code == 409
    body = {"name": "Default", "new_name": "z"}
    assert client.post("/api/groups/rename", json=body).status_code == 409
    body = {"name": "nope", "new_name": "z"}
    assert client.post("/api/groups/rename", json=body).status_code == 404

    # 項目の所属を変え(ドラッグでの移動)、残っている間は削除できない
    r = client.put("/api/programs/order", json={"ids": ["x"], "groups": {"x": "ops"}})
    assert r.json()[0]["group"] == "ops"
    assert client.post("/api/groups/delete", json={"name": "ops"}).status_code == 409
    assert (
        client.post("/api/groups/delete", json={"name": "Default"}).status_code == 409
    )
    client.put("/api/programs/order", json={"ids": ["x"], "groups": {"x": "Default"}})
    assert client.post("/api/groups/delete", json={"name": "ops"}).json() == ["Default"]
    r = client.put("/api/programs/order", json={"ids": [], "groups": {"x": ""}})
    assert r.status_code == 422


def test_bad_command_reports_400(client):
    """起動できないコマンドの失敗が、500 ではなく
    原因の分かるエラーとして UI に返ること。
    """
    p = client.post(
        "/api/programs", json={"id": "b", "name": "b", "command": "no-such-exe-xyz"}
    ).json()
    assert client.post(f"/api/programs/{p['id']}/start").status_code == 400


def test_shutdown_leaves_programs_running(tmp_path, monkeypatch):
    """ランチャー(アプリ)を終了しても、起動中のプログラムを止めないこと。
    次に起動したランチャーが同じプロセスを引き継げること。
    """

    monkeypatch.setenv("NOCT_LAUNCH_HOME", str(tmp_path))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        c.get(f"/?token={TOKEN}")
        p = c.post(
            "/api/programs", json={"id": "s", "name": "s", "command": SLEEPER}
        ).json()
        child = c.post(f"/api/programs/{p['id']}/start").json()["pid"]
    try:
        assert psutil.pid_exists(child)
        with TestClient(app, base_url="http://127.0.0.1") as c:
            c.get(f"/?token={TOKEN}")
            got = c.get("/api/programs").json()[0]
            assert got["state"] == "running" and got["pid"] == child
            c.post(f"/api/programs/{p['id']}/stop")
    finally:
        try:
            psutil.Process(child).kill()
        except psutil.Error:
            pass


def test_custom_program_via_api(client):
    """UI がカスタム型を登録・取得でき、コマンドが1つもない定義は 422 で弾くこと。"""
    cmds = {"start": "a", "stop": "b", "status": "c"}
    p = client.post(
        "/api/programs",
        json={"id": "vm", "name": "vm", "kind": "custom", "commands": cmds},
    ).json()
    assert p["kind"] == "custom" and p["commands"]["status"] == "c"
    assert p["state"] == "unknown" and p["busy"] is False
    r = client.post(
        "/api/programs",
        json={"id": "vm2", "name": "vm", "kind": "custom", "commands": {"start": ""}},
    )
    assert r.status_code == 422
    # コマンドはどれも任意。未設定の操作は 409(再起動は、再起動コマンドか、
    # 起動と停止の両方がないと 409)
    q = client.post(
        "/api/programs",
        json={
            "id": "m",
            "name": "m",
            "kind": "custom",
            "commands": {"start": "a", "status": "c"},
        },
    )
    assert q.status_code == 201
    qid = q.json()["id"]
    assert client.post(f"/api/programs/{qid}/stop").status_code == 409
    assert client.post(f"/api/programs/{qid}/restart").status_code == 409
    # モニタは統計コマンドがないと切り替えられない
    r = client.put(f"/api/programs/{qid}/monitor", json={"enabled": True})
    assert r.status_code == 409
    # カスタム型にフォルダを開く操作はない
    assert client.post(f"/api/programs/{p['id']}/open-explorer").status_code == 409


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
