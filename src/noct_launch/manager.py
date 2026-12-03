"""Program definitions, process lifecycle and resource sampling."""

from __future__ import annotations

import collections
import ctypes
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import psutil
from pydantic import BaseModel, Field, field_validator

from . import foreground
from .jobobject import JobObject

# ログの保存日数(これより古い日付別ログは削除する)
LOG_RETENTION_DAYS = 14


def default_home() -> Path:
    # 既定はリポジトリ直下の data/(src/noct_launch/manager.py の2つ上がリポジトリ)
    return Path(
        os.environ.get("NOCT_LAUNCH_HOME", Path(__file__).resolve().parents[2] / "data")
    )


# 作業フォルダを開いたあと前面に出すウィンドウのクラス名
_EXPLORER_CLASSES = {"CabinetWClass"}
_TERMINAL_CLASSES = {"CASCADIA_HOSTING_WINDOW_CLASS", "ConsoleWindowClass"}

HISTORY_LEN = 60  # samples kept per program
SAMPLE_INTERVAL = 2.0  # seconds
NCPU = psutil.cpu_count() or 1


# ターミナル用のエスケープシーケンス(色指定などの CSI と、タイトル設定などの OSC)。
# ブラウザの <pre> では解釈されず ESC がゴミとして見えるので、表示時に取り除く。
_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\].*?(?:\x07|\x1b\\)")


def _decode_line(line: bytes) -> str:
    """ログ1行をデコードする。

    ログには UTF-8(自前のマーカーや Python の出力)と、cmd.exe などが出す
    OEM コードページ(日本語環境なら CP932)の行が混在する。UTF-8 として
    厳密に読めればそれを採用し、だめなら OEM コードページで読む。
    """
    try:
        return line.decode("utf-8")
    except UnicodeDecodeError:
        return line.decode(f"cp{ctypes.windll.kernel32.GetOEMCP()}", errors="replace")


def default_cwd(command: str) -> str | None:
    """cwd 未設定時の既定値。コマンドの実行ファイルがフルパスなら、その親フォルダ。"""
    # Windows のコマンドライン解釈(引用符など)に合わせて先頭の引数を取り出す
    argc = ctypes.c_int()
    shell32 = ctypes.windll.shell32
    shell32.CommandLineToArgvW.restype = ctypes.POINTER(ctypes.c_wchar_p)
    argv = shell32.CommandLineToArgvW(command, ctypes.byref(argc))
    if not argv:
        return None
    try:
        exe = argv[0] if argc.value else ""
    finally:
        ctypes.windll.kernel32.LocalFree(argv)
    path = Path(exe)
    if path.drive and path.is_absolute() and path.parent.is_dir():
        return str(path.parent)
    return None


def clean_env() -> dict[str, str]:
    """ランチャー自身の venv の影響を除いた環境変数を返す。

    `uv run` は VIRTUAL_ENV を設定し、PATH の先頭に venv の Scripts を足す。
    そのまま子に渡すと、子の python や uv がランチャーの venv を使おうとする。
    """
    env = dict(os.environ)  # Windows ではキーが大文字に揃う
    if sys.prefix == sys.base_prefix:  # venv の外で動いている
        return env

    def norm(p: str) -> str:
        return os.path.normcase(os.path.normpath(p))

    # 自分の venv を指しているときだけ消す
    if "VIRTUAL_ENV" in env and norm(env["VIRTUAL_ENV"]) == norm(sys.prefix):
        del env["VIRTUAL_ENV"]
    if "PATH" in env:
        scripts = norm(os.path.join(sys.prefix, "Scripts"))
        env["PATH"] = os.pathsep.join(
            p for p in env["PATH"].split(os.pathsep) if norm(p) != scripts
        )
    return env


class ProgramIn(BaseModel):
    name: str = Field(min_length=1)
    command: str = Field(min_length=1)
    cwd: str = ""
    env: dict[str, str] = {}
    stop_timeout: float = Field(default=30.0, ge=0, le=60)
    # UI から別タブで開くリンク先。空なら無し。javascript: 等を防ぐため http(s) のみ許可
    url: str = ""

    @field_validator("url")
    @classmethod
    def _check_url(cls, v: str) -> str:
        v = v.strip()
        if v and not re.match(r"https?://\S+$", v, re.IGNORECASE):
            raise ValueError("URL は http:// または https:// で始めてください")
        return v


class Program(ProgramIn):
    id: str
    # 表示順(0 始まりの連番)。ProgramIn には含めない(編集で順序が変わらないように)
    order: int = 0


def _coerce_order(v: object) -> float:
    """programs.json の order を並べ替え用の数値にする。使えない値は末尾扱い(inf)。"""
    if isinstance(v, bool) or not isinstance(v, int | float):
        return math.inf
    return v if math.isfinite(v) else math.inf


@dataclass
class Run:
    proc: subprocess.Popen
    started_at: float
    stopping: bool = False
    # pid -> Process。CPU 使用率の計測に使い回す(_sample_one 参照)
    ps_cache: dict[int, psutil.Process] = field(default_factory=dict)
    cpu: collections.deque = field(
        default_factory=lambda: collections.deque(maxlen=HISTORY_LEN)
    )
    mem: collections.deque = field(
        default_factory=lambda: collections.deque(maxlen=HISTORY_LEN)
    )
    nproc: int = 0


class Manager:
    def __init__(self, home: Path | None = None) -> None:
        self.home = home or default_home()
        self.config_file = self.home / "programs.json"
        self.log_dir = self.home / "logs"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.purge_logs()
        self._lock = threading.RLock()
        self._programs: dict[str, Program] = {}
        self._runs: dict[str, Run] = {}
        self._job = JobObject()
        self._stop_evt = threading.Event()
        self._load()

    # ---- config -------------------------------------------------------
    def _load(self) -> None:
        if not self.config_file.exists():
            return
        loaded: list[tuple[float, int, Program]] = []
        for i, d in enumerate(json.loads(self.config_file.read_text(encoding="utf-8"))):
            # order が無い・数値でない・重複している・飛んでいる等でも落とさない。
            # 使える order で安定ソートし(同値や不正値はファイル上の位置順)、振り直す。
            key = _coerce_order(d.get("order"))
            loaded.append((key, i, Program(**{**d, "order": 0})))
        loaded.sort(key=lambda t: t[:2])
        for _, _, p in loaded:
            self._programs[p.id] = p
        self._renumber()

    def _renumber(self) -> None:
        """辞書の並びを正として order を 0..n-1 に振り直す。"""
        for i, p in enumerate(self._programs.values()):
            p.order = i

    def _save(self) -> None:
        self._renumber()
        data = [p.model_dump() for p in self._programs.values()]
        tmp = self.config_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.config_file)

    def list(self) -> list[Program]:
        with self._lock:
            return list(self._programs.values())

    def get(self, pid: str) -> Program:
        with self._lock:
            if pid not in self._programs:
                raise KeyError(pid)
            return self._programs[pid]

    def create(self, body: ProgramIn) -> Program:
        with self._lock:
            p = Program(id=uuid.uuid4().hex[:8], **body.model_dump())
            self._programs[p.id] = p
            self._save()
            return p

    def update(self, pid: str, body: ProgramIn) -> Program:
        with self._lock:
            old = self.get(pid)
            p = Program(id=pid, order=old.order, **body.model_dump())
            self._programs[pid] = p  # 既存キーへの代入なので辞書上の位置は変わらない
            self._save()
            return p

    def reorder(self, ids: list[str]) -> None:
        """ids の順に並べ替える。未知の id・重複は無視し、含まれないものは元の順で後ろに回す。"""
        with self._lock:
            first = [i for i in dict.fromkeys(ids) if i in self._programs]
            rest = [i for i in self._programs if i not in first]
            self._programs = {i: self._programs[i] for i in first + rest}
            self._save()

    def delete(self, pid: str) -> None:
        self.get(pid)
        self.stop(pid)
        with self._lock:
            self._programs.pop(pid, None)
            self._runs.pop(pid, None)
            self._save()

    # ---- lifecycle ----------------------------------------------------
    def log_path(self, pid: str, day: str | None = None) -> Path:
        # ログは日付ごとのファイル(logs/<id>.YYYY-MM-DD.log)に分ける
        return self.log_dir / f"{pid}.{day or time.strftime('%Y-%m-%d')}.log"

    def _log_files(self, pid: str) -> list[Path]:
        """古い順のログファイル一覧。日付なしの旧形式(<id>.log)は最も古い扱い。"""
        files = sorted(self.log_dir.glob(f"{pid}.????-??-??.log"))
        legacy = self.log_dir / f"{pid}.log"
        return ([legacy] if legacy.exists() else []) + files

    def purge_logs(self) -> None:
        """保存期間(LOG_RETENTION_DAYS)を過ぎたログを削除する。

        最終更新時刻で判定する。日付別ファイルはその日の最後の書き込みが基準になり、
        削除済みプログラムのログも同じ基準で消える。
        """
        limit = time.time() - LOG_RETENTION_DAYS * 86400
        for path in self.log_dir.glob("*.log"):
            try:
                if path.stat().st_mtime < limit:
                    path.unlink()
            except OSError:  # 他で開かれている等。次回の掃除で再試行する
                pass

    def _pump_log(self, pid: str, command: str, proc: subprocess.Popen) -> None:
        """子の出力をパイプから読み、日付別のログファイルへ書く(0時でファイルが替わる)。

        子の stdout にファイルを直接渡すと、実行中は 0 時を跨いでも切り替えられない。
        そのため一度パイプで受けてから自前で書く。パイプは、孫が掴んでいる間は
        閉じないので、スレッドはデーモンにして子の終了とは独立に走らせる。
        """
        day = ""
        log = None
        try:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            first = f"\n===== start {stamp}: {command}\n".encode()
            chunk = first
            while chunk:
                today = time.strftime("%Y-%m-%d")
                if today != day:
                    if log:
                        log.close()
                    log = open(self.log_path(pid, today), "ab")  # noqa: SIM115
                    if day:
                        self.purge_logs()
                    day = today
                log.write(chunk)
                log.flush()
                chunk = proc.stdout.read1(65536)  # type: ignore[union-attr]
        except (OSError, ValueError):
            pass
        finally:
            if log:
                log.close()

    def start(self, pid: str) -> None:
        with self._lock:
            prog = self.get(pid)
            run = self._runs.get(pid)
            if run and run.proc.poll() is None:
                raise RuntimeError("already running")

            # Python の子プロセスがすぐログを出すように PYTHONUNBUFFERED を注入する。
            # PYTHONIOENCODING は、パイプ接続の stdout/stderr がロケール(CP932)になり、
            # 絵文字などで UnicodeEncodeError(logging の --- Logging error ---)に
            # なるのを防ぐ。ログは UTF-8 優先で読むのでそのまま表示できる。
            # prog.env で上書きできる。
            env = {
                **clean_env(),
                "PYTHONUNBUFFERED": "1",
                "PYTHONIOENCODING": "utf-8",
                **prog.env,
            }
            # CTRL_BREAK_EVENT で穏やかに止めるため、独立したプロセスグループにする
            flags = subprocess.CREATE_NEW_PROCESS_GROUP
            # CREATE_NO_WINDOW を付けると子が別コンソールになり CTRL_BREAK_EVENT が
            # 届かなくなる。そのため、自前のコンソールがないとき(pythonw)だけ付ける。
            # (tray.py は非表示コンソールを確保するので、ここでは付かない)
            if not ctypes.windll.kernel32.GetConsoleWindow():
                flags |= subprocess.CREATE_NO_WINDOW

            # command は1つの文字列のまま渡す(Windows のコマンドライン解釈に
            # 従い、シェルは使わない)
            proc = subprocess.Popen(
                prog.command,
                cwd=prog.cwd or default_cwd(prog.command),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=flags,
            )
            threading.Thread(
                target=self._pump_log, args=(pid, prog.command, proc), daemon=True
            ).start()
            self._job.assign(int(proc._handle))  # type: ignore[attr-defined]
            self._runs[pid] = Run(proc=proc, started_at=time.time())

    def stop(self, pid: str) -> None:
        with self._lock:
            run = self._runs.get(pid)
            prog = self._programs.get(pid)
        if not run:
            return
        timeout = prog.stop_timeout if prog else 30.0
        run.stopping = True
        # シグナルを送る「前」にツリー全体を記録しておく。送った後だと親が先に終了し、
        # 孤児になった孫プロセスを children() で辿れず取りこぼす。
        victims = self._tree(run.proc.pid)
        if run.proc.poll() is None:
            # 子に届くのは、こちらにコンソールがあるときだけ。pythonw で
            # コンソールがないと何も起きず、timeout 待ちのあと強制終了になる。
            try:
                run.proc.send_signal(signal.CTRL_BREAK_EVENT)
            except Exception:  # noqa: S110, BLE001 送れなくても後段の wait/kill で止まる
                pass
            try:
                run.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                pass
        # 残っているもの(孤児になった孫を含む)は強制終了する
        for p in victims:
            try:
                p.kill()
            except psutil.Error:
                pass
        try:
            run.proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pass

    def restart(self, pid: str) -> None:
        self.stop(pid)
        self.start(pid)

    def stop_all(self) -> None:
        self._stop_evt.set()
        for pid in list(self._runs):
            self.stop(pid)

    @staticmethod
    def _tree(root_pid: int) -> list[psutil.Process]:
        try:
            root = psutil.Process(root_pid)
            return [root, *root.children(recursive=True)]
        except psutil.Error:
            return []

    # ---- status & sampling --------------------------------------------
    def status(self, pid: str) -> dict:
        with self._lock:
            run = self._runs.get(pid)
        if not run:
            return {"state": "stopped"}
        code = run.proc.poll()
        base = {
            "cpu_hist": list(run.cpu),
            "mem_hist": list(run.mem),
        }
        if code is None:
            return {
                "state": "running",
                "pid": run.proc.pid,
                "uptime": time.time() - run.started_at,
                "nproc": run.nproc,
                "cpu": run.cpu[-1] if run.cpu else 0.0,
                "mem": run.mem[-1] if run.mem else 0,
                **base,
            }
        state = "stopped" if run.stopping else ("exited" if code == 0 else "crashed")
        return {"state": state, "exit_code": code}

    def _sample_one(self, run: Run) -> None:
        procs = self._tree(run.proc.pid)
        cpu = 0.0
        mem = 0
        alive = set()
        for p in procs:
            alive.add(p.pid)
            # cpu_percent(None) は前回呼び出しからの差分を返すので、呼び出しを
            # またいで同じ Process オブジェクトを使う必要がある
            cached = run.ps_cache.setdefault(p.pid, p)
            try:
                cpu += cached.cpu_percent(None)
                mem += cached.memory_info().rss
            except psutil.Error:
                pass
        for gone in set(run.ps_cache) - alive:
            del run.ps_cache[gone]
        run.nproc = len(procs)
        # psutil はコア単位(最大 100×コア数)なので、コア数で割ってマシン全体に
        # 対する割合にする(タスクマネージャーと同じ)
        run.cpu.append(round(cpu / NCPU, 1))
        run.mem.append(mem)

    def sampler_loop(self) -> None:
        while not self._stop_evt.wait(SAMPLE_INTERVAL):
            with self._lock:
                runs = [r for r in self._runs.values() if r.proc.poll() is None]
            for r in runs:
                self._sample_one(r)

    def _workdir(self, pid: str) -> str:
        """起動時と同じ作業フォルダ(未設定ならコマンドの親フォルダ)。無ければ RuntimeError。"""
        prog = self.get(pid)
        d = prog.cwd or default_cwd(prog.command)
        if not d:
            raise RuntimeError("作業フォルダが未設定です")
        if not os.path.isdir(d):
            raise RuntimeError(f"作業フォルダが存在しません: {d}")
        return d

    def open_explorer(self, pid: str) -> None:
        d = self._workdir(pid)
        before = foreground.snapshot(_EXPLORER_CLASSES)
        # Job Object には入れない(ランチャー終了後もウィンドウを残す)
        os.startfile(d)
        # 既に開いているフォルダは新規ウィンドウにならないので、タイトル(フォルダ名)でも探す
        foreground.front_new_window(
            _EXPLORER_CLASSES, before, title=Path(d).name or None
        )

    def open_terminal(self, pid: str) -> None:
        d = self._workdir(pid)
        before = foreground.snapshot(_TERMINAL_CLASSES)
        if shutil.which("wt"):
            subprocess.Popen(["wt", "-d", d], env=clean_env())
        else:
            # Windows Terminal が無ければ新しいコンソールで cmd を開く
            subprocess.Popen(
                ["cmd.exe"],
                cwd=d,
                env=clean_env(),
                creationflags=subprocess.CREATE_NEW_CONSOLE,
            )
        foreground.front_new_window(_TERMINAL_CLASSES, before)

    def read_log(self, pid: str, max_bytes: int = 64 * 1024) -> str:
        self.get(pid)
        # 新しい日のファイルから遡って、max_bytes に達するまで連結する
        data = b""
        cut = False
        for path in reversed(self._log_files(pid)):
            remaining = max_bytes - len(data)
            try:
                with open(path, "rb") as f:
                    size = os.fstat(f.fileno()).st_size
                    if size >= remaining:
                        f.seek(size - remaining)
                        cut = True
                    data = f.read() + data
            except OSError:  # 読み出し中に purge で消えた等
                continue
            if cut:
                break
        if cut:
            # 先頭は途中で切れた行(マルチバイト文字の途中かもしれない)なので捨てる
            data = data.partition(b"\n")[2]
        text = "".join(_decode_line(ln) for ln in data.splitlines(keepends=True))
        return _ANSI_RE.sub("", text)
