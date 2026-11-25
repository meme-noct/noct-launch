from __future__ import annotations

import threading
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel

from .manager import Manager, ProgramIn

STATIC = Path(__file__).parent / "static"
LOCAL_HOSTS = {"127.0.0.1", "localhost"}

manager: Manager | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global manager
    manager = Manager()
    t = threading.Thread(target=manager.sampler_loop, daemon=True)
    t.start()
    yield
    manager.stop_all()


app = FastAPI(title="noct-lunch", lifespan=lifespan, docs_url=None, redoc_url=None)


@app.middleware("http")
async def local_only(request: Request, call_next):
    """DNS rebinding(Host)と CSRF(Origin)を防ぐ。

    任意のコマンドを実行できるアプリなので、どちらのチェックも外さないこと。
    テストの TestClient には base_url="http://127.0.0.1" が必要(なければ 403)。
    """
    host = (request.headers.get("host") or "").rsplit(":", 1)[0]
    if host not in LOCAL_HOSTS:
        return JSONResponse({"detail": "bad host"}, status_code=403)
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).hostname not in LOCAL_HOSTS:
        return JSONResponse({"detail": "bad origin"}, status_code=403)
    return await call_next(request)


def _view(pid: str) -> dict:
    p = manager.get(pid)
    return {**p.model_dump(), **manager.status(pid)}


def _guard(fn, pid: str):
    try:
        fn(pid)
    except KeyError:
        raise HTTPException(404, "unknown program")
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    except OSError as e:
        raise HTTPException(400, f"failed to launch: {e}")
    return _view(pid)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/programs")
def list_programs():
    return [_view(p.id) for p in manager.list()]


@app.post("/api/programs", status_code=201)
def create_program(body: ProgramIn):
    return _view(manager.create(body).id)


class OrderIn(BaseModel):
    ids: list[str]


# /api/programs/{pid} より前に定義すること(順序が逆だと "order" が pid として扱われる)
@app.put("/api/programs/order")
def reorder_programs(body: OrderIn):
    manager.reorder(body.ids)
    return [_view(p.id) for p in manager.list()]


@app.put("/api/programs/{pid}")
def update_program(pid: str, body: ProgramIn):
    try:
        manager.update(pid, body)
    except KeyError:
        raise HTTPException(404, "unknown program")
    return _view(pid)


@app.delete("/api/programs/{pid}", status_code=204)
def delete_program(pid: str):
    try:
        manager.delete(pid)
    except KeyError:
        raise HTTPException(404, "unknown program")


@app.post("/api/programs/{pid}/start")
def start(pid: str):
    return _guard(manager.start, pid)


@app.post("/api/programs/{pid}/stop")
def stop(pid: str):
    return _guard(manager.stop, pid)


@app.post("/api/programs/{pid}/restart")
def restart(pid: str):
    return _guard(manager.restart, pid)


@app.post("/api/programs/{pid}/open-explorer")
def open_explorer(pid: str):
    return _guard(manager.open_explorer, pid)


@app.post("/api/programs/{pid}/open-terminal")
def open_terminal(pid: str):
    return _guard(manager.open_terminal, pid)


@app.get("/api/programs/{pid}/log", response_class=PlainTextResponse)
def log(pid: str, max_bytes: int = 65536):
    try:
        return manager.read_log(pid, min(max_bytes, 1024 * 1024))
    except KeyError:
        raise HTTPException(404, "unknown program")
