"""CLI 型のユニットの起動・停止、状態の取得、メトリクスの計測、runs.json による再接続。

ユニット設定(Unit)の保存は UnitManager が持ち、ここは実行時の状態だけを扱う
(custom.controller の CustomUnitController と同じ分担)。
"""

from __future__ import annotations

import collections
import json
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import psutil

from ..win import foreground, winproc
from ..win.procutil import clean_env, default_cwd, kill_all, popen_command, tree
from ..win.winproc import AttachedProcess
from .files import write_json
from .logs import LogStore, write_marker
from .models import HISTORY_LEN, Unit

NCPU = psutil.cpu_count() or 1
STOP_TIMEOUT = 30.0  # 穏やかな停止(CTRL_BREAK)を待つ秒数。超えたら強制終了
# 再接続時に、保存したプロセス作成時刻と一致とみなす誤差(秒)。
# 同じ値を同じ API で読むので本来は完全一致する。PID の使い回しを見分けるためのもの
CREATE_TIME_TOLERANCE = 0.01
_ERROR_ACCESS_DENIED = 5


@dataclass
class Run:
    # 今回の起動で立ち上げたものは Popen、前回の起動から引き継いだものは AttachedProcess
    proc: subprocess.Popen | AttachedProcess
    started_at: float
    # 再接続時の本人確認用(runs.json に保存する)。取得できなければ None で、保存しない
    create_time: float | None = None
    stopping: bool = False
    # OS の PID -> Process。CPU 使用率の計測に使い回す(sample 参照)
    ps_cache: dict[int, psutil.Process] = field(default_factory=dict)
    cpu: collections.deque = field(
        default_factory=lambda: collections.deque(maxlen=HISTORY_LEN)
    )
    mem: collections.deque = field(
        default_factory=lambda: collections.deque(maxlen=HISTORY_LEN)
    )
    nproc: int = 0

    def running(self) -> bool:
        return self.proc.poll() is None


class CliUnitController:
    """CLI 型のユニットすべての実行時の状態(Run)。

    ロックの順序: get_unit(UnitManager のロックを取る)は、self._lock を持ったまま
    呼ばない。UnitManager はロックを持ったままこちらを呼ぶため。
    """

    def __init__(
        self, runs_file: Path, logs: LogStore, get_unit: Callable[[str], Unit]
    ) -> None:
        # 実行情報。ランチャーを起動し直したときの再接続に使う
        self.runs_file = runs_file
        self._logs = logs
        self._get_unit = get_unit  # 未知の id なら KeyError
        # start が確認から登録までを通して持つので、中で他のメソッドを呼べるよう RLock
        self._lock = threading.RLock()
        self._runs: dict[str, Run] = {}

    # ---- 状態の出し入れ(UnitManager のユニットの編集・削除に合わせる) ------------
    def forget(self, unit_id: str) -> None:
        with self._lock:
            self._runs.pop(unit_id, None)
            self._save_runs()

    def rename(self, old: str, new: str) -> None:
        # 停止済みの実行情報(終了コードの表示)も引き継ぐ
        with self._lock:
            if old in self._runs:
                self._runs[new] = self._runs.pop(old)
            self._save_runs()

    def is_running(self, unit_id: str) -> bool:
        """子プロセスが実行中か。"""
        with self._lock:
            run = self._runs.get(unit_id)
        return bool(run and run.running())

    def check_renamable(self, unit_id: str) -> None:
        """id を変えてよいか。実行中なら RuntimeError。

        実行中の子がログファイルを開いたまま書き続けるので、名前を変えられない。
        """
        if self.is_running(unit_id):
            raise RuntimeError(
                "実行中は ID を変更できません。停止してから、もう一度保存してください"
            )

    def check_kind_changeable(self, unit_id: str) -> None:
        """種類を変えてよいか。実行中なら RuntimeError(管理できないプロセスを残さない)。"""
        if self.is_running(unit_id):
            raise RuntimeError("実行中は種類を変更できません。先に停止してください")

    # ---- runs.json(再接続用の実行情報) ---------------------------------------
    def restore(self, unit_ids: set[str]) -> None:
        """前回の起動から動き続けているプロセスを、再び管理下に置く(ランチャーの起動時)。

        unit_ids は今の CLI 型ユニットの id。PID は使い回されるので、プロセス作成時刻も
        一致したものだけを本人とみなす。実行情報が壊れていても起動は止めない
        (再接続できないだけ)。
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
            for unit_id, rec in data.items():
                if unit_id not in unit_ids:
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
                    self._runs[unit_id] = run
            self._save_runs()  # 再接続できなかった実行情報を消す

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
                unit_id: {
                    "pid": r.proc.pid,
                    "create_time": r.create_time,
                    "started_at": r.started_at,
                }
                for unit_id, r in self._runs.items()
                if r.create_time is not None and r.running()
            }
            write_json(self.runs_file, data)

    # ---- 起動・停止 ------------------------------------------------------
    def start(self, unit_id: str) -> None:
        unit = self._get_unit(unit_id)
        with self._lock:
            if self.is_running(unit_id):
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
            # 子の出力はファイルへ直接書かせる。パイプで受けると、ランチャーが
            # 終了したときに子の書き込みが失敗し、子が落ちることがあるため
            with self._logs.open_run(unit_id, "start", unit.command, started_at) as log:
                proc = self._spawn(unit.command, unit.cwd, env, log)
            try:
                create_time = psutil.Process(proc.pid).create_time()
            except psutil.Error:  # 既に終了している。再接続の対象にしない
                create_time = None
            self._runs[unit_id] = Run(
                proc=proc, started_at=started_at, create_time=create_time
            )
            self._save_runs()

    @staticmethod
    def _spawn(command: str, cwd: str, env: dict[str, str], log) -> subprocess.Popen:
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
            return popen_command(
                command,
                cwd=cwd,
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
        write_marker(
            log,
            "(注意) ランチャーが Job Object から抜けられないため、"
            "ランチャーの終了時に一緒に終了する可能性があります",
        )
        return proc

    def stop(self, unit_id: str) -> None:
        with self._lock:
            run = self._runs.get(unit_id)
        if not run:
            return
        run.stopping = True
        # シグナルを送る「前」にツリー全体を控えておく。送った後だと親が先に終了し、
        # 孤児になった孫プロセスを children() で辿れず取りこぼす。
        victims = tree(run.proc.pid)
        if run.running():
            # 子は専用コンソールにいるので、補助プロセス経由で送る。
            # 送れなくても後段の wait / kill で止まる
            winproc.send_ctrl_break(run.proc.pid)
            try:
                run.proc.wait(timeout=STOP_TIMEOUT)
            except subprocess.TimeoutExpired:
                pass
        # 残っているもの(孤児になった孫を含む)は強制終了する
        kill_all(victims)
        try:
            run.proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pass
        self._save_runs()

    def restart(self, unit_id: str) -> None:
        self.stop(unit_id)
        self.start(unit_id)

    def stop_all(self) -> None:
        """すべて停止する。ランチャーの終了時には呼ばない(管理対象は動かし続ける)。"""
        with self._lock:
            ids = list(self._runs)
        for unit_id in ids:
            self.stop(unit_id)

    # ---- 状態・計測 ------------------------------------------------------
    def status(self, unit_id: str) -> dict:
        with self._lock:
            run = self._runs.get(unit_id)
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

    def sample_all(self) -> None:
        """実行中のものをすべて計測する(UnitManager.sampler_loop から定期的に呼ぶ)。"""
        with self._lock:
            runs = [r for r in self._runs.values() if r.running()]
        for r in runs:
            self.sample(r)

    @staticmethod
    def sample(run: Run) -> None:
        """プロセスツリー全体の CPU・メモリを1回計測して、履歴に足す。"""
        procs = tree(run.proc.pid)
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

    def read_log(self, unit_id: str, max_bytes: int) -> str:
        return self._logs.read_tail(unit_id, max_bytes)

    # ---- フォルダ・ターミナルを開く --------------------------------------------
    def workdir(self, unit_id: str) -> str:
        """起動時と同じ作業フォルダ(cwd。空ならコマンドの親フォルダ)。無ければ RuntimeError。"""
        unit = self._get_unit(unit_id)
        d = unit.cwd or default_cwd(unit.command)
        if not d:
            raise RuntimeError(
                "作業フォルダを特定できません(作業フォルダが未設定で、"
                "コマンドもフルパスではありません)"
            )
        if not os.path.isdir(d):
            raise RuntimeError(f"作業フォルダが存在しません: {d}")
        return d

    def open_explorer(self, unit_id: str) -> None:
        d = self.workdir(unit_id)
        before = foreground.snapshot(foreground.EXPLORER_CLASSES)
        # Job Object には入れない(ランチャー終了後もウィンドウを残す)
        os.startfile(d)
        # 既に開いているフォルダは新規ウィンドウにならないので、タイトル(フォルダ名)でも探す
        foreground.front_new_window(
            foreground.EXPLORER_CLASSES, before, title=Path(d).name or None
        )

    def open_terminal(self, unit_id: str) -> None:
        d = self.workdir(unit_id)
        before = foreground.snapshot(foreground.TERMINAL_CLASSES)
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
        foreground.front_new_window(foreground.TERMINAL_CLASSES, before)
