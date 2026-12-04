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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import psutil
from pydantic import BaseModel, Field, field_validator, model_validator

from . import custom, foreground, templates, winproc
from .custom import CustomState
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
# カスタム型の操作のコマンドを起動できなかったときの印(Windows の終了コードは
# 符号なしなので、負の値と重ならない)
_SPAWN_FAILED = -1
# 再起動(停止 → 起動)の途中で、停止を確かめる間隔(秒)
WAIT_POLL_INTERVAL = 2.0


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


class Commands(BaseModel):
    """カスタム型の各コマンド。取り決めは docs/custom-commands.md を参照。"""

    start: str = ""
    stop: str = ""
    restart: str = ""  # 空なら停止 → 起動
    status: str = ""
    stats: str = ""
    terminal: str = ""
    log: str = ""

    @field_validator("*")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


# id の書式。ログのファイル名(logs/<id>.<日時>.log)や URL にそのまま使うので、
# どの OS のファイル名でも問題にならない文字に限る。小文字だけにするのは、Windows
# (と macOS の既定)のファイル名が大文字小文字を区別せず、ログが混ざるのを防ぐため
ID_MAX_LEN = 32
_ID_RE = re.compile(rf"[a-z0-9_][a-z0-9_-]{{0,{ID_MAX_LEN - 1}}}")
# 使えない id。Windows の予約デバイス名(拡張子を付けてもファイル名にできない)と、
# API のパスと重なるもの(PUT /api/programs/order は並べ替え)。
# Unix 系の予約名("." と "..")は文字種で弾ける。先頭の "-" はコマンドの
# オプションと紛らわしいので書式で禁止している
_RESERVED_IDS = frozenset(
    {"con", "prn", "aux", "nul", "order"}
    | {f"{d}{i}" for d in ("com", "lpt") for i in range(10)}
)


def check_id(v: str) -> str:
    """UI・API から指定された id を確かめる。使えなければ ValueError。"""
    if not _ID_RE.fullmatch(v):
        raise ValueError(
            f"ID は半角の小文字英数字と _ - で、{ID_MAX_LEN}文字までにしてください"
            "(先頭に - は使えません)"
        )
    if v in _RESERVED_IDS:
        raise ValueError(f"ID に「{v}」は使えません(予約されている名前です)")
    return v


class ProgramBase(BaseModel):
    name: str = Field(min_length=1)
    # "cli": command を常駐プロセスとして起動する / "custom": commands の各コマンドで扱う
    # programs.json に kind がない項目(旧形式)は cli
    kind: Literal["cli", "custom"] = "cli"
    command: str = ""  # cli のときのみ
    commands: Commands | None = None  # custom のときのみ
    # UI から別タブで開くリンク先。空なら無し。javascript: 等を防ぐため http(s) のみ許可
    url: str = ""

    @field_validator("url")
    @classmethod
    def _check_url(cls, v: str) -> str:
        v = v.strip()
        if v and not re.match(r"https?://\S+$", v, re.IGNORECASE):
            raise ValueError("URL は http:// または https:// で始めてください")
        return v

    @model_validator(mode="after")
    def _check_kind(self) -> ProgramBase:
        # 種類に関係しない側は捨てる(保存時に混ざらないように)
        if self.kind == "cli":
            self.command = self.command.strip()
            self.commands = None
            if not self.command:
                raise ValueError("コマンドを入力してください")
        else:
            self.command = ""
            c = self.commands
            # コマンドはどれも任意(監視だけ・ターミナルを開くだけの項目も作れる)。
            # 何も設定されていない項目は、何もできないので保存させない
            if not (c and any(getattr(c, k) for k in Commands.model_fields)):
                raise ValueError("コマンドを1つ以上入力してください")
        return self

    def dump(self) -> dict:
        """programs.json に書く形。種類に関係しない項目は出さない。"""
        d = self.model_dump()
        d.pop("commands" if self.kind == "cli" else "command")
        return d


class ProgramIn(ProgramBase):
    """UI・API からの登録・編集の内容。id は利用者が決める(必須)。"""

    id: str

    @field_validator("id")
    @classmethod
    def _check_id(cls, v: str) -> str:
        return check_id(v)


class Program(ProgramBase):
    # programs.json から読むときは書式を確かめない(手で書かれた id もそのまま使う)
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
        self._customs: dict[str, CustomState] = {}  # カスタム型の実行時の状態
        self._stop_evt = threading.Event()
        # アプリ全体の設定。起動時に1回だけ読む(変えたら再起動が必要)
        # ファイルがなければ、既定値をコメントで書いた雛形を作る
        custom.ensure_settings_file(self.home / "settings.toml")
        self.settings = custom.load_settings(self.home / "settings.toml")
        # テンプレート定義も同様に、なければ既定のコピー(コメントアウト)を作る
        templates.ensure_user_file(self.home / "custom-templates.toml")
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
        data = [p.dump() for p in self._programs.values()]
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
                if pid not in self._programs or self._programs[pid].kind != "cli":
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

    def _check_unique(self, new_id: str, own: str | None = None) -> None:
        # 手で書かれた programs.json には大文字の id もありうるので、大文字小文字を
        # 無視して比べる(ログのファイル名が Windows では区別されないため)
        for i in self._programs:
            if i != own and i.lower() == new_id.lower():
                raise RuntimeError(f"ID「{new_id}」は既に使われています")

    def create(self, body: ProgramIn) -> Program:
        with self._lock:
            self._check_unique(body.id)
            p = Program(**body.model_dump())
            self._programs[p.id] = p
            self._save()
            return p

    def update(self, pid: str, body: ProgramIn) -> Program:
        with self._lock:
            old = self.get(pid)
            new_id = body.id
            if new_id != pid:
                # 変更できるかを先に確かめる(種類の変更などを途中まで適用しないように)
                self._check_unique(new_id, own=pid)
                self._check_renamable(pid)
                # 実行中でないことを確かめたので、この後の種類の変更の確認では失敗しない
                self._rename_logs(pid, new_id)
            if old.kind != body.kind:
                run = self._runs.get(pid)
                if run and run.proc.poll() is None:
                    raise RuntimeError(
                        "実行中は種類を変更できません。先に停止してください"
                    )
                if self._customs.get(pid) and self._customs[pid].op:
                    raise RuntimeError("操作の実行中は種類を変更できません")
                self._runs.pop(pid, None)
                self._customs.pop(pid, None)
            p = Program(order=old.order, **body.model_dump())
            if new_id == pid:
                self._programs[pid] = (
                    p  # 既存キーへの代入なので辞書上の位置は変わらない
                )
                self._save()
                return p
            # 表示順を保ったままキーを付け替える
            self._programs = {
                (new_id if k == pid else k): (p if k == pid else v)
                for k, v in self._programs.items()
            }
            # 停止済みの記録(終了コードの表示)やカスタム型の状態も引き継ぐ
            if pid in self._runs:
                self._runs[new_id] = self._runs.pop(pid)
            if pid in self._customs:
                self._customs[new_id] = self._customs.pop(pid)
            self._save()
            self._save_runs()
            return p

    def _check_renamable(self, pid: str) -> None:
        """id を変えてよいか。実行中・操作中なら RuntimeError。

        CLI は実行中の子がログファイルを開いたまま書き続けるので、名前を変えられない。
        カスタム型は状態コマンドで分かる範囲で確かめる(状態が不明・状態コマンドなし
        の場合は確かめられないので、UI 側で利用者に注意を出す)。
        """
        msg = "実行中は ID を変更できません。停止してから、もう一度保存してください"
        if self.get(pid).kind == "cli":
            run = self._runs.get(pid)
            if run and run.proc.poll() is None:
                raise RuntimeError(msg)
            return
        st = self._custom_status(pid)
        if st["busy"]:
            raise RuntimeError("操作の実行中は ID を変更できません")
        if st["state"] in ("running", "starting", "stopping", "restarting"):
            raise RuntimeError(msg)

    def _rename_logs(self, old: str, new: str) -> None:
        """ログファイルの名前を新しい id に付け替える。

        1つでも失敗したら(使用中など)元に戻して RuntimeError にする。ログが新旧の
        id に分かれて残ったり、書き込み中のファイルと食い違ったりしないように。
        """
        done: list[tuple[Path, Path]] = []
        try:
            for src in self._log_files(old):
                dst = src.with_name(new + src.name[len(old) :])
                src.rename(dst)
                done.append((src, dst))
        except OSError as e:
            for src, dst in reversed(done):
                try:
                    dst.rename(src)
                except OSError:
                    pass
            raise RuntimeError(
                f"ログファイルの名前を変更できませんでした({e.strerror or e})。"
                "実行中の場合は、停止してから、もう一度保存してください"
            ) from e

    def reorder(self, ids: list[str]) -> None:
        """ids の順に並べ替える。未知の id・重複は無視し、含まれないものは元の順で後ろに回す。"""
        with self._lock:
            first = [i for i in dict.fromkeys(ids) if i in self._programs]
            rest = [i for i in self._programs if i not in first]
            self._programs = {i: self._programs[i] for i in first + rest}
            self._save()

    def delete(self, pid: str) -> None:
        # CLI は止めてから消す(管理できないプロセスを残さない)。カスタム型は
        # 登録を消すだけで、仮想環境には触れない(ランチャーの終了時と同じ)
        if self.get(pid).kind == "cli":
            self.stop(pid)
        with self._lock:
            self._programs.pop(pid, None)
            self._runs.pop(pid, None)
            self._customs.pop(pid, None)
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
        if self.get(pid).kind == "custom":
            return self._custom_begin(pid, "start")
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
        if self.get(pid).kind == "custom":
            return self._custom_begin(pid, "stop")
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
        if self.get(pid).kind == "custom":
            return self._custom_begin(pid, "restart")
        self.stop(pid)
        self.start(pid)

    def stop_all(self) -> None:
        """CLI をすべて停止する。ランチャーの終了時には呼ばない(管理対象は動かし続ける)。"""
        for pid in list(self._runs):
            self.stop(pid)

    def close(self) -> None:
        """ランチャーの終了処理。計測スレッドを止めるだけで、プログラムには触れない。"""
        self._stop_evt.set()

    # ---- カスタム型 ----------------------------------------------------
    def _custom(self, pid: str) -> tuple[Program, CustomState]:
        with self._lock:
            prog = self.get(pid)
            if pid not in self._customs:
                # 登録直後(ランチャーの起動直後を含む)の一定時間は、実行中を確認できたら
                # モニタを有効にする
                self._customs[pid] = CustomState(
                    startup_until=time.monotonic() + self.settings.transition_timeout
                )
            return prog, self._customs[pid]

    def _custom_begin(self, pid: str, op: str) -> None:
        """起動・停止・再起動をバックグラウンドで始める(VM の起動などは時間がかかる)。"""
        prog, st = self._custom(pid)
        c = prog.commands
        assert c is not None
        # コマンドはどれも任意。未設定の操作は実行しない(再起動は、再起動コマンドか、
        # 起動と停止の両方があるときだけできる)
        if op == "start" and not c.start:
            raise RuntimeError("起動コマンドが設定されていません")
        if op == "stop" and not c.stop:
            raise RuntimeError("停止コマンドが設定されていません")
        if op == "restart" and not (c.restart or (c.start and c.stop)):
            raise RuntimeError(
                "再起動コマンド、または起動と停止の両方のコマンドが設定されていません"
            )
        with st.lock:
            if st.op:
                raise RuntimeError("操作の実行中です。終わるまでお待ちください")
            st.op, st.error, st.waiting = op, "", None
        threading.Thread(
            target=self._custom_op, args=(pid, prog, st, op), daemon=True
        ).start()

    def _custom_op(self, pid: str, prog: Program, st: CustomState, op: str) -> None:
        c = prog.commands
        assert c is not None
        if op == "restart" and not c.restart:
            # 再起動コマンドが空なら、停止 → 停止の確認 → 起動。VM の停止は
            # shutdown を送ってすぐ返るので、止まりきる前に起動しないよう確かめる。
            # 状態コマンドがなければ確かめようがないので、確認は飛ばす
            steps = [("stop", c.stop)]
            if c.status:
                steps.append(("wait-stopped", ""))
            steps.append(("start", c.start))
        else:
            steps = [(op, getattr(c, op))]
        error = ""
        for name, command in steps:
            if name == "wait-stopped":
                if not self._wait_state(pid, st, "stopped"):
                    error = "停止を確認できなかったため、起動しませんでした"
                    break
                continue
            code = self._run_logged(pid, name, command)
            if code != 0:
                label = {"start": "起動", "stop": "停止", "restart": "再起動"}[name]
                error = (
                    f"{label}コマンドがタイムアウトしました"
                    if code is None
                    else f"{label}コマンドを実行できませんでした"
                    if code == _SPAWN_FAILED
                    else f"{label}コマンドが終了コード {code} で失敗しました"
                )
                break
        with st.lock:
            st.op, st.error = None, error
            if not error:
                deadline = time.monotonic() + self.settings.transition_timeout
                if c.status:  # 状態コマンドがなければ、確かめられないので待たない
                    st.waiting = ("stopped" if op == "stop" else "running", deadline)
                if op == "stop":
                    # 停止のあとは、統計が取れなくなったら待たずにモニタを無効にする
                    st.stop_pending = True
                else:
                    # 起動・再起動のあとは、一定時間内に統計が取れたらモニタを有効にする
                    st.stop_pending = False
                    st.arm_until = deadline
        if not error:
            self.check_status(pid)  # 待たずに一度確かめる(既に目的の状態かもしれない)

    def _run_logged(self, pid: str, name: str, command: str) -> int | None:
        """操作のコマンドを実行し、出力と終了コードをログに残す。"""
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(self.log_path(pid), "ab") as log:
            log.write(f"\n===== {name} {stamp}: {command}\n".encode())
            log.flush()
            try:
                proc = subprocess.Popen(
                    command,  # 1つの文字列のまま渡す(シェルは使わない)
                    cwd=default_cwd(command),
                    env=clean_env(),
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except OSError as e:
                log.write(f"===== 起動できませんでした: {e}\n".encode())
                return _SPAWN_FAILED
            try:
                code = proc.wait(timeout=self.settings.op_timeout)
            except subprocess.TimeoutExpired:
                custom.kill_tree(proc.pid)
                log.write("===== タイムアウトしたため強制終了しました\n".encode())
                return None
            log.write(f"===== exit code {code}\n".encode())
            return code

    def _wait_state(self, pid: str, st: CustomState, target: str) -> bool:
        """状態が target になるまで(上限 transition_timeout)状態コマンドで確かめる。"""
        end = time.monotonic() + self.settings.transition_timeout
        while True:
            self.check_status(pid)
            if st.state == target:
                return True
            if time.monotonic() > end or self._stop_evt.wait(WAIT_POLL_INTERVAL):
                return False

    def _capture(self, st: CustomState, kind: str, command: str) -> tuple | None:
        """状態・統計・ログのコマンドを実行する。同じ種類が実行中なら None(重ねない)。"""
        with st.lock:
            if kind in st.busy:
                return None
            st.busy.add(kind)
        try:
            code, out = custom.run_capture(
                command,
                clean_env(),
                default_cwd(command),
                self.settings.check_timeout,
                merge_stderr=kind == "log",
            )
        finally:
            with st.lock:
                st.busy.discard(kind)
        text = "".join(_decode_line(ln) for ln in out.splitlines(keepends=True))
        return code, _ANSI_RE.sub("", text)

    def check_status(self, pid: str) -> None:
        """状態コマンドを実行して結果を記録し、続けて統計のモニタを更新する。

        状態コマンドがなければ状態は記録しない(バッジも出さない)。
        """
        try:
            prog, st = self._custom(pid)
        except KeyError:  # 削除された
            return
        assert prog.commands is not None
        if prog.commands.status:
            r = self._capture(st, "status", prog.commands.status)
            if r is None:
                return
            code, text = r
            # 終了コード 0 なら実行中、それ以外なら停止。タイムアウト・起動失敗は不明
            state = (
                "unknown" if code is None else ("running" if code == 0 else "stopped")
            )
            with st.lock:
                st.state, st.detail = state, custom.first_line(text)
                if st.waiting and st.waiting[0] == state:
                    st.waiting = None
        self._check_monitor(prog, st)

    def _check_monitor(self, prog: Program, st: CustomState) -> None:
        """統計のモニタ(統計コマンドの定期実行)を、取れたかどうかに応じて切り替える。

        有効になる: ランチャーの起動直後(登録直後)の一定時間内に「実行中」を確認したとき /
          起動・再起動のあと一定時間内に統計が取れたとき(一定時間 = transition_timeout)
        無効になる: 統計が取れない状態が一定時間続いたとき / 停止のあとに統計が
          取れなくなったとき
        統計が取れた = 統計コマンドが成功して値を読めた。状態コマンドがあるときは、
        「実行中」であることも要る(docker stats は止まったコンテナでも 0 で成功するため)。
        """
        c = prog.commands
        assert c is not None
        limit = self.settings.transition_timeout
        now = time.monotonic()
        with st.lock:
            if not c.stats:
                st.monitor = False
                return
            if c.status and st.state == "running" and now < st.startup_until:
                st.monitor = True
            # モニタが無効でも、起動・再起動の直後は統計を試す(取れたら有効にする)
            if not (st.monitor or now < st.arm_until):
                return
            running = not c.status or st.state == "running"
        cpu = mem = None
        if running:
            r = self._capture(st, "stats", c.stats)
            if r is None:  # 前回の統計コマンドがまだ終わっていない
                return
            if r[0] == 0:
                cpu, mem = custom.parse_stats(r[1])
        got = cpu is not None or mem is not None
        with st.lock:
            if got:
                st.cpu.append(cpu)
                st.mem.append(mem)
                st.monitor, st.fail_since = True, None
                return
            if not running:
                st.cpu.clear()
                st.mem.clear()
            if not st.monitor:
                return
            if st.fail_since is None:
                st.fail_since = now
            if st.stop_pending or now - st.fail_since >= limit:
                st.monitor, st.fail_since, st.stop_pending = False, None, False

    def set_monitor(self, pid: str, enabled: bool) -> None:
        """統計のモニタを手動で切り替える(画面のチェックボックス)。"""
        prog, st = self._custom(pid)
        if not (prog.commands and prog.commands.stats):
            raise RuntimeError("統計コマンドが設定されていません")
        with st.lock:
            st.monitor, st.fail_since, st.stop_pending = enabled, None, False
            if not enabled:
                st.arm_until = 0.0  # 起動直後の自動有効化も取り消す
        if enabled:  # 次の定期実行を待たずに、一度取得する
            threading.Thread(target=self.check_status, args=(pid,), daemon=True).start()

    def custom_loop(self) -> None:
        """カスタム型の状態を定期的に取得する。遅いコマンドが他を待たせないよう別スレッドで。"""
        while True:
            with self._lock:
                ids = [
                    p.id
                    for p in self._programs.values()
                    if p.kind == "custom"
                    and p.commands
                    and (p.commands.status or p.commands.stats)
                ]
            for pid in ids:
                threading.Thread(
                    target=self.check_status, args=(pid,), daemon=True
                ).start()
            if self._stop_evt.wait(self.settings.check_interval):
                return

    def _custom_status(self, pid: str) -> dict:
        prog, st = self._custom(pid)
        with st.lock:
            if st.waiting and time.monotonic() > st.waiting[1]:
                st.waiting = None  # 上限を過ぎたら、取得した状態をそのまま出す
            if st.op:
                state = {"start": "starting", "stop": "stopping"}.get(
                    st.op, "restarting"
                )
            elif st.waiting:
                state = "starting" if st.waiting[0] == "running" else "stopping"
            elif not (prog.commands and prog.commands.status):
                state = "none"  # 状態コマンドがない。バッジを出さない
            else:
                state = st.state or "unknown"
            d = {
                "state": state,
                "busy": st.op is not None,
                "detail": st.detail,
                "error": st.error,
                "monitor": st.monitor,
            }
            cpu = [v for v in st.cpu if v is not None]
            mem = [v for v in st.mem if v is not None]
            if st.monitor:
                if st.cpu and st.cpu[-1] is not None:
                    d |= {"cpu": st.cpu[-1], "cpu_hist": cpu}
                if st.mem and st.mem[-1] is not None:
                    d |= {"mem": st.mem[-1], "mem_hist": mem}
            return d

    @staticmethod
    def _tree(root_pid: int) -> list[psutil.Process]:
        try:
            root = psutil.Process(root_pid)
            return [root, *root.children(recursive=True)]
        except psutil.Error:
            return []

    # ---- status & sampling --------------------------------------------
    def status(self, pid: str) -> dict:
        if self.get(pid).kind == "custom":
            return self._custom_status(pid)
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
        if self.get(pid).kind == "custom":
            raise RuntimeError("カスタム型の項目では、フォルダを開けません")
        d = self._workdir(pid)
        before = foreground.snapshot(_EXPLORER_CLASSES)
        # Job Object には入れない(ランチャー終了後もウィンドウを残す)
        os.startfile(d)
        # 既に開いているフォルダは新規ウィンドウにならないので、タイトル(フォルダ名)でも探す
        foreground.front_new_window(
            _EXPLORER_CLASSES, before, title=Path(d).name or None
        )

    def open_terminal(self, pid: str) -> None:
        prog = self.get(pid)
        if prog.kind == "custom":
            return self._open_custom_terminal(prog)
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

    @staticmethod
    def _open_custom_terminal(prog: Program) -> None:
        command = prog.commands.terminal if prog.commands else ""
        if not command:
            raise RuntimeError("ターミナルのコマンドが設定されていません")
        before = foreground.snapshot(_TERMINAL_CLASSES)
        # ssh などのコンソールアプリを直接指定しても見えるよう、新しいコンソールで開く
        # (wt のような GUI アプリなら、コンソールは作られない)
        subprocess.Popen(
            command,  # 1つの文字列のまま渡す(シェルは使わない)
            cwd=default_cwd(command),
            env=clean_env(),
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
        foreground.front_new_window(_TERMINAL_CLASSES, before)

    def read_log(self, pid: str, max_bytes: int = 64 * 1024) -> str:
        prog = self.get(pid)
        if prog.kind == "custom" and prog.commands and prog.commands.log:
            return self._custom_log(prog, max_bytes)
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

    def _custom_log(self, prog: Program, max_bytes: int) -> str:
        """ログコマンドの出力を返す。前回の実行が終わっていなければ、前回の出力を返す。"""
        assert prog.commands is not None
        _, st = self._custom(prog.id)
        r = self._capture(st, "log", prog.commands.log)
        if r is None:
            return st.last_log
        code, text = r
        if code is None:
            text += "\n===== ログコマンドがタイムアウトしたか、実行できませんでした\n"
        text = text[-max_bytes:]
        st.last_log = text
        return text
