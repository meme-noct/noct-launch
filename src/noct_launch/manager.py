"""Program definitions, process lifecycle and resource sampling."""

from __future__ import annotations

import collections
import ctypes
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import psutil
from pydantic import BaseModel, Field, field_validator

from . import foreground, winproc
from .winproc import AttachedProcess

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
STOP_TIMEOUT = 30.0  # 穏やかな停止(CTRL_BREAK)を待つ秒数。超えたら強制終了
# 再接続時に、保存したプロセス作成時刻と一致とみなす誤差(秒)。
# 同じ値を同じ API で読むので本来は完全一致する。PID の使い回しを見分けるためのもの
CREATE_TIME_TOLERANCE = 0.01
_ERROR_ACCESS_DENIED = 5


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


def _write_json(path: Path, data: object) -> None:
    # 書き込み途中で落ちても壊れたファイルが残らないよう、一時ファイルから置き換える
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _coerce_order(v: object) -> float:
    """programs.json の order を並べ替え用の数値にする。使えない値は末尾扱い(inf)。"""
    if isinstance(v, bool) or not isinstance(v, int | float):
        return math.inf
    return v if math.isfinite(v) else math.inf


@dataclass
class Run:
    # 今回の起動で立ち上げたものは Popen、前回の起動から引き継いだものは AttachedProcess
    proc: subprocess.Popen | AttachedProcess
    started_at: float
    # 再接続時の本人確認用(runs.json に保存する)。取得できなければ None で、保存しない
    create_time: float | None = None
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
        # 実行中のプログラムの記録。ランチャーを起動し直したときの再接続に使う
        self.runs_file = self.home / "runs.json"
        self.log_dir = self.home / "logs"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.purge_logs()
        self._lock = threading.RLock()
        self._programs: dict[str, Program] = {}
        self._runs: dict[str, Run] = {}
        self._stop_evt = threading.Event()
        self._load()
        self._load_runs()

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
        _write_json(self.config_file, data)

    # ---- runs (再接続用の記録) ----------------------------------------
    def _load_runs(self) -> None:
        """前回の起動から動き続けているプログラムを、再び管理下に置く。

        PID は使い回されるので、プロセス作成時刻も一致したものだけを本人とみなす。
        記録が壊れていても起動は止めない(再接続できないだけ)。
        """
        try:
            data = json.loads(self.runs_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        with self._lock:
            for pid, rec in data.items():
                if pid not in self._programs:
                    continue
                try:
                    run = self._reattach(
                        int(rec["pid"]),
                        float(rec["create_time"]),
                        float(rec["started_at"]),
                    )
                except (KeyError, TypeError, ValueError):
                    continue
                if run:
                    self._runs[pid] = run
            self._save_runs()  # 再接続できなかった記録を消す

    @staticmethod
    def _reattach(os_pid: int, create_time: float, started_at: float) -> Run | None:
        # 先にハンドルを開く。開いている間は PID が使い回されないので、
        # その後の作成時刻の照合が確かになる
        proc = AttachedProcess.open(os_pid)
        if not proc:
            return None
        try:
            actual = psutil.Process(os_pid).create_time()
        except psutil.Error:
            actual = None
        if (
            proc.poll() is not None
            or actual is None
            or abs(actual - create_time) > CREATE_TIME_TOLERANCE
        ):
            proc.close()
            return None
        return Run(proc=proc, started_at=started_at, create_time=create_time)

    def _save_runs(self) -> None:
        with self._lock:
            data = {
                pid: {
                    "pid": r.proc.pid,
                    "create_time": r.create_time,
                    "started_at": r.started_at,
                }
                for pid, r in self._runs.items()
                if r.create_time is not None and r.proc.poll() is None
            }
            _write_json(self.runs_file, data)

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
            self._save_runs()

    # ---- lifecycle ----------------------------------------------------
    def log_path(self, pid: str, stamp: str | None = None) -> Path:
        """ログファイルのパス。起動ごとに logs/<id>.<YYYY-MM-DD_HHMMSS>.log を作る。

        子がランチャーを介さずファイルへ直接書く(ランチャーが終了しても書き続け
        られるように)ため、実行中にファイルを切り替えることはできない。
        """
        return self.log_dir / f"{pid}.{stamp or time.strftime('%Y-%m-%d_%H%M%S')}.log"

    def _log_files(self, pid: str) -> list[Path]:
        """古い順のログファイル一覧。日付なしの旧形式(<id>.log)は最も古い扱い。

        旧形式の日付別(<id>.YYYY-MM-DD.log)と起動ごと(<id>.YYYY-MM-DD_HHMMSS.log)は
        名前順がそのまま時系列になる(同じ日なら '.' < '_' で日付別が先)。
        """
        files = sorted(self.log_dir.glob(f"{pid}.????-??-??*.log"))
        legacy = self.log_dir / f"{pid}.log"
        return ([legacy] if legacy.exists() else []) + files

    def purge_logs(self) -> None:
        """保存期間(LOG_RETENTION_DAYS)を過ぎたログを削除する。

        最終更新時刻で判定する。各ファイルの最後の書き込みが基準になり、
        削除済みプログラムのログも同じ基準で消える。実行中の子が開いているファイルは
        削除に失敗するので、そのまま残る。
        """
        limit = time.time() - LOG_RETENTION_DAYS * 86400
        for path in self.log_dir.glob("*.log"):
            try:
                if path.stat().st_mtime < limit:
                    path.unlink()
            except OSError:  # 他で開かれている等。次回の掃除で再試行する
                pass

    def start(self, pid: str) -> None:
        with self._lock:
            prog = self.get(pid)
            run = self._runs.get(pid)
            if run and run.proc.poll() is None:
                raise RuntimeError("already running")

            # Python の子プロセスがすぐログを出すように PYTHONUNBUFFERED を注入する。
            # PYTHONIOENCODING は、ファイルへの stdout/stderr がロケール(CP932)になり、
            # 絵文字などで UnicodeEncodeError(logging の --- Logging error ---)に
            # なるのを防ぐ。ログは UTF-8 優先で読むのでそのまま表示できる。
            env = {
                **clean_env(),
                "PYTHONUNBUFFERED": "1",
                "PYTHONIOENCODING": "utf-8",
            }
            started_at = time.time()
            stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started_at))
            # 子の出力はファイルへ直接書かせる。パイプで受けると、ランチャーが
            # 終了したときに子の書き込みが失敗し、子が落ちることがあるため
            with open(self.log_path(pid), "ab") as log:
                log.write(f"\n===== start {stamp}: {prog.command}\n".encode())
                log.flush()
                proc = self._spawn(prog.command, env, log)
            try:
                create_time = psutil.Process(proc.pid).create_time()
            except psutil.Error:  # 既に終了している。再接続の対象にしない
                create_time = None
            self._runs[pid] = Run(
                proc=proc, started_at=started_at, create_time=create_time
            )
            self._save_runs()

    @staticmethod
    def _spawn(command: str, env: dict[str, str], log) -> subprocess.Popen:
        """ランチャーの終了に巻き込まれない形で子を起動する。

        - CREATE_NO_WINDOW: 子に専用の(ウィンドウのない)コンソールを持たせる。
          ランチャーのコンソールを共有すると、ランチャーの終了やコンソールを閉じた
          ときに子も終了する。停止時の CTRL_BREAK は winproc.send_ctrl_break で送る。
        - CREATE_NEW_PROCESS_GROUP: CTRL_BREAK をこのツリーだけに送るため。
        - CREATE_BREAKAWAY_FROM_JOB: ランチャー自身が KILL_ON_JOB_CLOSE の Job に
          入っていた場合(起動元のツールによる)に、そこから抜けるため。
          Job が抜けることを許していなければ付けずに起動し直し、その旨をログに書く。
        """
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP

        def popen(extra: int) -> subprocess.Popen:
            # command は1つの文字列のまま渡す(Windows のコマンドライン解釈に
            # 従い、シェルは使わない)
            return subprocess.Popen(
                command,
                cwd=default_cwd(command),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=flags | extra,
            )

        try:
            return popen(subprocess.CREATE_BREAKAWAY_FROM_JOB)
        except OSError as e:
            if getattr(e, "winerror", None) != _ERROR_ACCESS_DENIED:
                raise
        proc = popen(0)
        log.write(
            "===== (注意) ランチャーが Job Object から抜けられないため、"
            "ランチャーの終了時に一緒に終了する可能性があります\n".encode()
        )
        log.flush()
        return proc

    def stop(self, pid: str) -> None:
        with self._lock:
            run = self._runs.get(pid)
        if not run:
            return
        run.stopping = True
        # シグナルを送る「前」にツリー全体を記録しておく。送った後だと親が先に終了し、
        # 孤児になった孫プロセスを children() で辿れず取りこぼす。
        victims = self._tree(run.proc.pid)
        if run.proc.poll() is None:
            # 子は専用コンソールにいるので、補助プロセス経由で送る。
            # 送れなくても後段の wait / kill で止まる
            winproc.send_ctrl_break(run.proc.pid)
            try:
                run.proc.wait(timeout=STOP_TIMEOUT)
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
        self._save_runs()

    def restart(self, pid: str) -> None:
        self.stop(pid)
        self.start(pid)

    def stop_all(self) -> None:
        """すべて停止する。ランチャーの終了時には呼ばない(管理対象は動かし続ける)。"""
        for pid in list(self._runs):
            self.stop(pid)

    def close(self) -> None:
        """ランチャーの終了処理。計測スレッドを止めるだけで、プログラムには触れない。"""
        self._stop_evt.set()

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
        day = time.strftime("%Y-%m-%d")
        while not self._stop_evt.wait(SAMPLE_INTERVAL):
            # 常駐し続けても古いログが溜まらないよう、日付が変わったら掃除する
            if (today := time.strftime("%Y-%m-%d")) != day:
                day = today
                self.purge_logs()
            with self._lock:
                runs = [r for r in self._runs.values() if r.proc.poll() is None]
            for r in runs:
                self._sample_one(r)

    def _workdir(self, pid: str) -> str:
        """起動時と同じ作業フォルダ(コマンドの親フォルダ)。無ければ RuntimeError。"""
        prog = self.get(pid)
        d = default_cwd(prog.command)
        if not d:
            raise RuntimeError(
                "作業フォルダを特定できません(コマンドがフルパスではありません)"
            )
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
