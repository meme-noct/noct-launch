from __future__ import annotations

import secrets
import threading
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
)
from pydantic import BaseModel, field_validator

from .core.audit import DeniedLog, OperationLog, describe_client
from .core.manager import Manager
from .core.models import ProgramIn, check_group
from .custom.templates import load_templates

STATIC = Path(__file__).parent / "static"
STATIC_JS = frozenset(p.name for p in STATIC.glob("*.js"))
# UI のファイルは毎回、更新されていないかを確かめさせる(変わっていなければ 304)。
# ランチャーを更新したあと、キャッシュに残った古い JS と新しい JS が混ざらないように
NO_CACHE = {"Cache-Control": "no-cache"}
LOCAL_HOSTS = {"127.0.0.1", "localhost"}
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
ALLOWED_FETCH_SITES = frozenset({"same-origin", "none"})
SECURITY_HEADERS = {
    # クリックジャッキング対策(古いブラウザ向けの X-Frame-Options と CSP の両方)
    "X-Frame-Options": "DENY",
    # script-src: スクリプトは static の .js だけ。インラインのスクリプトやイベント
    # ハンドラ属性は動かないので、エスケープ漏れがあっても注入されたものは実行されない。
    # object-src / base-uri は script-src を迂回する手段(プラグイン、<base> による
    # 読み込み先のすり替え)を塞ぐ
    "Content-Security-Policy": (
        "frame-ancestors 'none'; script-src 'self'; object-src 'none'; base-uri 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    # 「URLを開く」で外部へ出るとき、Referer 経由で URL が漏れないように
    "Referrer-Policy": "no-referrer",
}

# 起動ごとに作り直すアクセストークン(Jupyter 方式)。ファイルには書かない。
# 同じマシンの別ユーザーのプロセスや、Host / Origin チェックをすり抜ける
# ブラウザ経由の攻撃から、127.0.0.1 の口を守るため。
TOKEN = secrets.token_urlsafe(32)
# ランチャーを再起動すればトークンが変わって無効になるので、期限は長めでよい。
# ブラウザを閉じても締め出されないよう、セッション Cookie にはしない。
COOKIE_MAX_AGE = 30 * 24 * 3600

UNAUTHORIZED_HTML = """<!doctype html><meta charset="utf-8"><title>noct-launch</title>
<p>noct-launch: 認証が必要です。</p>
<p>タスクトレイの「UIを開く」か、コンソールに表示された URL(<code>?token=</code> 付き)から開いてください。
ランチャーを再起動した場合は、以前の URL は使えません。</p>"""


def login_url(port: int) -> str:
    """トークン付きの UI の URL(ブラウザで開く用)。"""
    return f"http://127.0.0.1:{port}/?token={TOKEN}"


def _token_ok(value: str | None) -> bool:
    # str 同士だと非 ASCII を含む入力で TypeError になるので bytes で比べる
    return value is not None and secrets.compare_digest(
        value.encode("utf-8"), TOKEN.encode("ascii")
    )


def _cookie_name(request: Request) -> str:
    # Cookie はポートで分離されないため、ポートごとに名前を変える
    # (別ポートで2つ起動したときに上書きし合わないように)
    return f"noct_launch_token_{request.url.port or 80}"


manager: Manager | None = None
audit: OperationLog | None = None
denied: DeniedLog | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global manager, audit, denied
    manager = Manager()
    audit = OperationLog(manager.home / "operations.log")
    denied = DeniedLog(manager.home / "denied.log")
    for loop in (manager.sampler_loop, manager.custom_loop):
        threading.Thread(target=loop, daemon=True).start()
    yield
    # 管理下のプログラムは止めない(次の起動で runs.json から再接続する)
    manager.close()
    audit.close()
    denied.close()


app = FastAPI(title="noct-launch", lifespan=lifespan, docs_url=None, redoc_url=None)


@app.middleware("http")
async def local_only(request: Request, call_next):
    """DNS rebinding(Host)と CSRF(Origin)を防ぐ。

    任意のコマンドを実行できるアプリなので、どちらのチェックも外さないこと。
    テストの TestClient には base_url="http://127.0.0.1" が必要(なければ 403)。
    続けてトークンを検証する(_require_token)。
    """
    host = (request.headers.get("host") or "").rsplit(":", 1)[0]
    if host not in LOCAL_HOSTS:
        _denied(request, "bad-host")
        return JSONResponse({"detail": "bad host"}, status_code=403)
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).hostname not in LOCAL_HOSTS:
        _denied(request, "bad-origin")
        return JSONResponse({"detail": "bad origin"}, status_code=403)
    # Origin が付かない書き込み(古い形式のフォーム送信など)も、ブラウザが付ける
    # Sec-Fetch-Site で弾く。ヘッダのない非ブラウザのクライアント(curl 等)は通す。
    site = request.headers.get("sec-fetch-site")
    if (
        request.method not in SAFE_METHODS
        and site is not None
        and site not in ALLOWED_FETCH_SITES
    ):
        _denied(request, "cross-site")
        return JSONResponse({"detail": "cross-site request"}, status_code=403)
    return await _require_token(request, call_next)


def _denied(request: Request, reason: str) -> None:
    """弾いたリクエストを denied.log に残す。URL はクエリを除く(トークンを書かないため)。"""
    if denied is None:
        return
    h = request.headers
    denied.record(
        reason,
        request.method,
        request.url.path,
        *_client(request),
        {
            "host": h.get("host"),
            "origin": h.get("origin"),
            "sec-fetch-site": h.get("sec-fetch-site"),
        },
    )


def _client(request: Request) -> tuple[str | None, int | None, str | None]:
    """監査ログに渡す接続元(IP, ポート, UA)。分からないものは None。"""
    c = request.client
    return (
        c.host if c else None,
        c.port if c else None,
        request.headers.get("user-agent"),
    )


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """全レスポンス(401 / 403 を含む)にブラウザ向けの防御ヘッダを付ける。

    local_only より後に登録して外側に置くことで、拒否応答にも付く。
    Cache-Control: no-store は付けない(静的ファイルの再取得が増えるだけのため。
    UI のファイルには個別に no-cache を付けて、更新の確認だけさせる)。
    """
    resp = await call_next(request)
    resp.headers.update(SECURITY_HEADERS)
    return resp


async def _require_token(request: Request, call_next):
    """トークンを持たないリクエストを拒否する。

    `/?token=...` で来たら Cookie に交換し、トークンを消した URL へリダイレクトする
    (アドレスバーや画面共有にトークンを残さないため)。Cookie は HttpOnly(JS から
    読ませない)と SameSite=Strict(他サイト起点のリクエストに付けさせない)にする。
    Host / Origin のチェックとは独立した防御なので、どちらかを外す理由にしないこと。
    """
    name = _cookie_name(request)
    query = request.query_params.get("token")
    if request.url.path == "/" and query is not None:
        if not _token_ok(query):
            _denied(request, "bad-token")
            return HTMLResponse(UNAUTHORIZED_HTML, status_code=401)
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie(
            name,
            TOKEN,
            max_age=COOKIE_MAX_AGE,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return resp
    if _token_ok(request.cookies.get(name)):
        return await call_next(request)
    _denied(request, "no-token")
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": "unauthorized"}, status_code=401)
    return HTMLResponse(UNAUTHORIZED_HTML, status_code=401)


def _view(pid: str) -> dict:
    p = manager.get(pid)
    return {**p.model_dump(), **manager.status(pid)}


@contextmanager
def _http_errors(not_found: str = "unknown program"):
    """Manager の例外を HTTP のエラーにする。未知の id は 404、操作できない状態は 409。"""
    try:
        yield
    except KeyError:
        raise HTTPException(404, not_found)
    except RuntimeError as e:
        raise HTTPException(409, str(e))


def _audited(request: Request, action: str, pid: str, fn, detail: str = ""):
    """fn() を実行し、成功・失敗を操作の記録(operations.log)に残す。

    接続元は request から取る。失敗した場合は、例外をそのまま投げ直す。
    """

    def record(result: str, info: object) -> None:
        if audit:
            client = describe_client(*_client(request))
            audit.record(action, pid, result, info, client)

    try:
        result = fn()
    except Exception as e:
        record("error", str(e) or type(e).__name__)
        raise
    record("ok", detail)
    return result


def _guard(fn, pid: str):
    """起動・停止などの操作を実行して、操作後の項目を返す。"""
    with _http_errors():
        try:
            fn(pid)
        except OSError as e:
            raise HTTPException(400, f"failed to launch: {e}")
    return _view(pid)


def _audited_guard(request: Request, action: str, fn, pid: str):
    """_guard に操作の記録を付けたもの。

    カスタム型の起動・停止・再起動は裏で実行されるので、記録されるのは
    「受け付けたか」まで(結果はその項目のログに残る)。
    """
    return _guard(lambda p: _audited(request, action, p, lambda: fn(p)), pid)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers=NO_CACHE)


@app.get("/static/{name}")
def static_js(name: str):
    """UI の JS(ES modules)。配るのは static 直下の .js だけ。

    Windows の mimetypes はレジストリを参照するので、.js が text/plain になる環境が
    ある。module script は MIME 型を厳密に確かめて読み込みを拒むため、型を明示する。
    名前は一覧と照合する(パスを組み立てて static の外に届かないように)。
    """
    if name not in STATIC_JS:
        raise HTTPException(404)
    return FileResponse(
        STATIC / name, media_type="text/javascript; charset=utf-8", headers=NO_CACHE
    )


@app.get("/api/templates")
def list_templates():
    """カスタム型のテンプレート(編集画面用)。開くたびに読み直す。"""
    templates, warnings = load_templates(manager.home / "custom-templates.toml")
    return {"templates": templates, "warnings": warnings}


@app.get("/api/programs")
def list_programs():
    return [_view(p.id) for p in manager.list()]


@app.post("/api/programs", status_code=201)
def create_program(body: ProgramIn, request: Request):
    with _http_errors():  # id の重複は 409
        _audited(request, "create", body.id, lambda: manager.create(body), body.kind)
        return _view(body.id)


class OrderIn(BaseModel):
    ids: list[str]
    # 別のグループへ移した項目(id → グループ名)。ドラッグでの移動に使う
    groups: dict[str, str] = {}

    @field_validator("groups")
    @classmethod
    def _check_groups(cls, v: dict[str, str]) -> dict[str, str]:
        return {i: check_group(g) for i, g in v.items()}


# /api/programs/{pid} より前に定義すること(順序が逆だと "order" が pid として扱われる)
@app.put("/api/programs/order")
def reorder_programs(body: OrderIn):
    manager.reorder(body.ids, body.groups)
    return [_view(p.id) for p in manager.list()]


# ---- グループ ------------------------------------------------------------
# グループ名には "/" なども使えるので、URL のパスには入れず本文で受け取る。
# 並べ替えと同じく、操作の記録(operations.log)の対象外(即時実行される外部コマンドがなく、将来的に実行される外部コマンドにも影響しない為)


class GroupIn(BaseModel):
    name: str

    @field_validator("name")
    @classmethod
    def _check_name(cls, v: str) -> str:
        return check_group(v)


class GroupRenameIn(GroupIn):
    new_name: str

    @field_validator("new_name")
    @classmethod
    def _check_new_name(cls, v: str) -> str:
        return check_group(v)


class GroupOrderIn(BaseModel):
    names: list[str]


@app.get("/api/groups")
def list_groups():
    return manager.groups()


@app.post("/api/groups", status_code=201)
def add_group(body: GroupIn):
    with _http_errors():  # 名前の重複は 409
        manager.add_group(body.name)
    return manager.groups()


@app.put("/api/groups/order")
def reorder_groups(body: GroupOrderIn):
    manager.reorder_groups(body.names)
    return manager.groups()


@app.post("/api/groups/rename")
def rename_group(body: GroupRenameIn):
    with _http_errors("unknown group"):  # 未知は 404、Default・名前の重複は 409
        manager.rename_group(body.name, body.new_name)
    return manager.groups()


@app.post("/api/groups/delete")
def delete_group(body: GroupIn):
    with _http_errors("unknown group"):  # 未知は 404、Default・項目が残れば 409
        manager.delete_group(body.name)
    return manager.groups()


@app.put("/api/programs/{pid}")
def update_program(pid: str, body: ProgramIn, request: Request):
    with _http_errors():
        detail = f"-> {body.id}" if body.id != pid else ""
        p = _audited(request, "update", pid, lambda: manager.update(pid, body), detail)
    return _view(p.id)  # id を変更した場合は新しい id


@app.delete("/api/programs/{pid}", status_code=204)
def delete_program(pid: str, request: Request):
    with _http_errors():
        _audited(request, "delete", pid, lambda: manager.delete(pid))


@app.post("/api/programs/{pid}/start")
def start(pid: str, request: Request):
    return _audited_guard(request, "start", manager.start, pid)


@app.post("/api/programs/{pid}/stop")
def stop(pid: str, request: Request):
    return _audited_guard(request, "stop", manager.stop, pid)


@app.post("/api/programs/{pid}/restart")
def restart(pid: str, request: Request):
    return _audited_guard(request, "restart", manager.restart, pid)


class MonitorIn(BaseModel):
    enabled: bool


@app.put("/api/programs/{pid}/monitor")
def set_monitor(pid: str, body: MonitorIn):
    """統計のモニタ(カスタム型)の有効・無効を切り替える。"""
    with _http_errors():
        manager.set_monitor(pid, body.enabled)
    return _view(pid)


@app.post("/api/programs/{pid}/open-explorer")
def open_explorer(pid: str):
    return _guard(manager.open_explorer, pid)  # 記録しない(操作の記録の対象外)


@app.post("/api/programs/{pid}/open-terminal")
def open_terminal(pid: str, request: Request):
    return _audited_guard(request, "terminal", manager.open_terminal, pid)


@app.get("/api/programs/{pid}/log", response_class=PlainTextResponse)
def log(pid: str, max_bytes: int = 65536):
    with _http_errors():
        return manager.read_log(pid, min(max_bytes, 1024 * 1024))
