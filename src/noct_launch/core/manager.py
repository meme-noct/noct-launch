"""ユニット設定の保存、CLI 型のプロセスの起動・停止・計測、種類ごとの処理の振り分け。

カスタム型の操作・状態は custom.controller、ログファイルは core.logs、
ユニット設定の型は core.models にある。
"""

from __future__ import annotations

import collections
import json
import math
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import psutil

from ..custom import templates
from ..custom.controller import CustomController
from ..win import foreground, winproc
from ..win.procutil import clean_env, default_cwd, kill_all, popen_command, tree
from ..win.winproc import AttachedProcess
from . import migrate
from .files import read_user_text, write_json
from .logs import LogStore, write_marker
from .models import DEFAULT_GROUP, HISTORY_LEN, Unit, UnitIn, check_group
from .settings import ensure_settings_file, load_settings


def default_home() -> Path:
    # 既定はリポジトリ直下の data/(src/noct_launch/core/manager.py の3つ上がリポジトリ)
    return Path(
        os.environ.get("NOCT_LAUNCH_HOME", Path(__file__).resolve().parents[3] / "data")
    )


# 作業フォルダを開いたあと前面に出すウィンドウのクラス名
_EXPLORER_CLASSES = {"CabinetWClass"}
_TERMINAL_CLASSES = {"CASCADIA_HOSTING_WINDOW_CLASS", "ConsoleWindowClass"}

SAMPLE_INTERVAL = 2.0  # seconds
NCPU = psutil.cpu_count() or 1
STOP_TIMEOUT = 30.0  # 穏やかな停止(CTRL_BREAK)を待つ秒数。超えたら強制終了
# 再接続時に、保存したプロセス作成時刻と一致とみなす誤差(秒)。
# 同じ値を同じ API で読むので本来は完全一致する。PID の使い回しを見分けるためのもの
CREATE_TIME_TOLERANCE = 0.01
_ERROR_ACCESS_DENIED = 5


def _coerce_order(v: object) -> float:
    """units.json の order を並べ替え用の数値にする。使えない値は末尾扱い(inf)。"""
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
    # OS の PID -> Process。CPU 使用率の計測に使い回す(_sample_one 参照)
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
        self.units_file = self.home / "units.json"
        # 旧形式(programs.json)からの移行。読み込みより前に行う
        migrate.migrate_units_file(self.units_file)
        # グループの並び順(空のグループも含む)。ユニットの所属は units.json の group
        self.groups_file = self.home / "groups.json"
        # 実行情報。ランチャーを起動し直したときの再接続に使う
        self.runs_file = self.home / "runs.json"
        self.logs = LogStore(self.home / "logs")
        self.logs.purge()
        self._lock = threading.RLock()
        self._units: dict[str, Unit] = {}
        self._groups: list[str] = []
        self._runs: dict[str, Run] = {}
        self._stop_evt = threading.Event()
        # ランチャー設定。起動時に1回だけ読む(変えたら再起動が必要)
        # ファイルがなければ、既定値をコメントで書いた雛形を作る
        ensure_settings_file(self.home / "settings.toml")
        # カスタム型の実行時の状態
        self.custom = CustomController(
            load_settings(self.home / "settings.toml"),
            self.logs,
            self.get,
            self.list,
            self._stop_evt,
        )
        # テンプレート定義も同様に、なければ既定のコピー(コメントアウト)を作る
        templates.ensure_user_file(self.home / "custom-templates.toml")
        self._load()
        self._load_groups()
        self._load_runs()

    # ---- config -------------------------------------------------------
    def _load(self) -> None:
        if not self.units_file.exists():
            return
        loaded: list[tuple[float, int, Unit]] = []
        # 手で編集されうるので BOM 付きも読む
        for i, d in enumerate(json.loads(read_user_text(self.units_file))):
            # order が無い・数値でない・重複している・飛んでいる等でも落とさない。
            # 使える order で安定ソートし(同値や不正値はファイル上の位置順)、振り直す。
            key = _coerce_order(d.get("order"))
            loaded.append((key, i, Unit(**{**d, "order": 0})))
        loaded.sort(key=lambda t: t[:2])
        for _, _, p in loaded:
            self._units[p.id] = p
        self._renumber()

    def _renumber(self) -> None:
        """辞書の並びを正として order を 0..n-1 に振り直す。"""
        for i, p in enumerate(self._units.values()):
            p.order = i

    def _load_groups(self) -> None:
        """groups.json を読み、ユニットの group と食い違わないように補う。

        無い・壊れている・手で書き換えられた場合も起動は止めない。使えない名前と
        重複は捨て、ユニットが使っているのに一覧に無いグループと Default は末尾に足す
        (ファイルへは次に保存するときに書く)。
        """
        try:
            data = json.loads(read_user_text(self.groups_file))
        except (OSError, ValueError):
            data = []
        names = data if isinstance(data, list) else []
        groups: list[str] = []
        for n in names:
            try:
                g = check_group(n) if isinstance(n, str) else None
            except ValueError:
                g = None
            if g is not None and g not in groups:
                groups.append(g)
        self._groups = groups
        self._sync_groups()

    def _sync_groups(self) -> None:
        """ユニットが使っているグループと Default を、グループの一覧の末尾に補う。"""
        for g in [DEFAULT_GROUP, *(p.group for p in self._units.values())]:
            if g not in self._groups:
                self._groups.append(g)

    def _save(self) -> None:
        self._renumber()
        self._sync_groups()
        data = [p.dump() for p in self._units.values()]
        write_json(self.units_file, data)
        write_json(self.groups_file, self._groups)

    # ---- runs (再接続用の実行情報) ----------------------------------------
    def _load_runs(self) -> None:
        """前回の起動から動き続けている CLI 型ユニットのプロセスを、再び管理下に置く。

        PID は使い回されるので、プロセス作成時刻も一致したものだけを本人とみなす。
        実行情報が壊れていても起動は止めない(再接続できないだけ)。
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
                if unit_id not in self._units or self._units[unit_id].kind != "cli":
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
                if r.create_time is not None and r.proc.poll() is None
            }
            write_json(self.runs_file, data)

    def list(self) -> list[Unit]:
        with self._lock:
            return list(self._units.values())

    def get(self, unit_id: str) -> Unit:
        with self._lock:
            if unit_id not in self._units:
                raise KeyError(unit_id)
            return self._units[unit_id]

    def _check_unique(self, new_id: str, own: str | None = None) -> None:
        # 手で書かれた units.json には大文字の id もありうるので、大文字小文字を
        # 無視して比べる(ログのファイル名が Windows では区別されないため)
        for i in self._units:
            if i != own and i.lower() == new_id.lower():
                raise RuntimeError(f"ID「{new_id}」は既に使われています")

    def create(self, body: UnitIn) -> Unit:
        with self._lock:
            self._check_unique(body.id)
            p = Unit(**body.model_dump())
            self._units[p.id] = p
            self._save()
            return p

    def update(self, unit_id: str, body: UnitIn) -> Unit:
        with self._lock:
            old = self.get(unit_id)
            renaming = body.id != unit_id
            # 変更できるかを先に確かめる(種類の変更などを途中まで適用しないように)
            if renaming:
                self._check_unique(body.id, own=unit_id)
                self._check_renamable(unit_id)
            if old.kind != body.kind:
                self._check_kind_changeable(unit_id)
            if renaming:
                # 失敗したら(使用中など)元に戻して RuntimeError になる
                self.logs.rename(unit_id, body.id)
            # ここから先は失敗しない
            if old.kind != body.kind:
                # 種類ごとの実行時の状態は引き継がない
                self._runs.pop(unit_id, None)
                self.custom.forget(unit_id)
            p = Unit(order=old.order, **body.model_dump())
            if renaming:
                self._rekey(unit_id, p)
            else:
                # 既存キーへの代入なので辞書上の位置は変わらない
                self._units[unit_id] = p
                self._save()
            return p

    def _rekey(self, old_id: str, p: Unit) -> None:
        """old_id のユニットを、表示順を保ったまま p(新しい id)に付け替えて保存する。"""
        self._units = {
            (p.id if k == old_id else k): (p if k == old_id else v)
            for k, v in self._units.items()
        }
        # 停止済みの実行情報(終了コードの表示)やカスタム型の状態も引き継ぐ
        if old_id in self._runs:
            self._runs[p.id] = self._runs.pop(old_id)
        self.custom.rename(old_id, p.id)
        self._save()
        self._save_runs()

    def _cli_running(self, unit_id: str) -> bool:
        """CLI の子プロセスが実行中か。"""
        with self._lock:
            run = self._runs.get(unit_id)
        return bool(run and run.proc.poll() is None)

    def _check_kind_changeable(self, unit_id: str) -> None:
        """種類を変えてよいか。実行中・操作中なら RuntimeError。"""
        if self._cli_running(unit_id):
            raise RuntimeError("実行中は種類を変更できません。先に停止してください")
        if self.custom.is_busy(unit_id):
            raise RuntimeError("操作の実行中は種類を変更できません")

    def _check_renamable(self, unit_id: str) -> None:
        """id を変えてよいか。実行中・操作中なら RuntimeError。

        CLI は実行中の子がログファイルを開いたまま書き続けるので、名前を変えられない。
        カスタム型は状態コマンドで分かる範囲で確かめる(状態が不明・状態コマンドなし
        の場合は確かめられないので、UI 側で利用者に注意を出す)。
        """
        msg = "実行中は ID を変更できません。停止してから、もう一度保存してください"
        if self.get(unit_id).kind == "cli":
            if self._cli_running(unit_id):
                raise RuntimeError(msg)
            return
        st = self.custom.status(unit_id)
        if st["busy"]:
            raise RuntimeError("操作の実行中は ID を変更できません")
        if st["state"] in ("running", "starting", "stopping", "restarting"):
            raise RuntimeError(msg)

    def reorder(self, ids: list[str], groups: dict[str, str] | None = None) -> None:
        """ids の順に並べ替え、groups(id → グループ名)のユニットを別のグループへ移す。

        未知の id・重複は無視し、含まれないものは元の順で後ろに回す。グループの一覧に
        無いグループへ移した場合は、一覧の末尾に足す。表示はグループごとに分けて、
        グループの中ではこの並びの順に出す。
        """
        groups = {i: check_group(g) for i, g in (groups or {}).items()}
        with self._lock:
            first = [i for i in dict.fromkeys(ids) if i in self._units]
            rest = [i for i in self._units if i not in first]
            self._units = {i: self._units[i] for i in first + rest}
            for i, g in groups.items():
                if (p := self._units.get(i)) and p.group != g:
                    self._units[i] = p.model_copy(update={"group": g})
            self._save()

    # ---- グループ -----------------------------------------------------
    def groups(self) -> list[str]:
        """グループの名前(表示順。空のグループと Default を含む)。"""
        with self._lock:
            return list(self._groups)

    def _check_group_free(self, name: str) -> None:
        if name in self._groups:
            raise RuntimeError(f"グループ「{name}」は既にあります")

    def _check_group_editable(self, name: str, action: str) -> None:
        if name not in self._groups:
            raise KeyError(name)
        if name == DEFAULT_GROUP:
            raise RuntimeError(f"「{DEFAULT_GROUP}」グループは{action}できません")

    def add_group(self, name: str) -> None:
        """空のグループを末尾に作る。同じ名前があれば RuntimeError。"""
        name = check_group(name)
        with self._lock:
            self._check_group_free(name)
            self._groups.append(name)
            self._save()

    def rename_group(self, name: str, new_name: str) -> None:
        """グループの名前を変え、所属するユニットの group も書き換える。

        Default は変えられない。既にある名前にはできない(統合はしない)。
        """
        new_name = check_group(new_name)
        with self._lock:
            self._check_group_editable(name, "名前を変更")
            if new_name == name:
                return
            self._check_group_free(new_name)
            self._groups[self._groups.index(name)] = new_name
            for i, p in self._units.items():
                if p.group == name:
                    self._units[i] = p.model_copy(update={"group": new_name})
            self._save()

    def delete_group(self, name: str) -> None:
        """空のグループを消す。Default と、ユニットが残っているグループは消せない。"""
        with self._lock:
            self._check_group_editable(name, "削除")
            if any(p.group == name for p in self._units.values()):
                raise RuntimeError(
                    f"グループ「{name}」にはユニットが残っています。"
                    "ユニットを別のグループへ移すか削除してから、もう一度削除してください"
                )
            self._groups.remove(name)
            self._save()

    def reorder_groups(self, names: list[str]) -> None:
        """names の順にグループを並べ替える。未知の名前・重複は無視し、
        含まれないものは元の順で後ろに回す(reorder と同じ規則)。
        """
        with self._lock:
            first = [g for g in dict.fromkeys(names) if g in self._groups]
            self._groups = first + [g for g in self._groups if g not in first]
            self._save()

    def delete(self, unit_id: str) -> None:
        # CLI は止めてから消す(管理できないプロセスを残さない)。カスタム型は
        # 登録を消すだけで、仮想環境には触れない(ランチャーの終了時と同じ)
        if self.get(unit_id).kind == "cli":
            self.stop(unit_id)
        with self._lock:
            self._units.pop(unit_id, None)
            self._runs.pop(unit_id, None)
            self.custom.forget(unit_id)
            self._save()
            self._save_runs()

    # ---- lifecycle ----------------------------------------------------
    def start(self, unit_id: str) -> None:
        if self.get(unit_id).kind == "custom":
            return self.custom.begin(unit_id, "start")
        with self._lock:
            unit = self.get(unit_id)
            if self._cli_running(unit_id):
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
            with self.logs.open_run(unit_id, "start", unit.command, started_at) as log:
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
        if self.get(unit_id).kind == "custom":
            return self.custom.begin(unit_id, "stop")
        with self._lock:
            run = self._runs.get(unit_id)
        if not run:
            return
        run.stopping = True
        # シグナルを送る「前」にツリー全体を控えておく。送った後だと親が先に終了し、
        # 孤児になった孫プロセスを children() で辿れず取りこぼす。
        victims = tree(run.proc.pid)
        if run.proc.poll() is None:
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
        if self.get(unit_id).kind == "custom":
            return self.custom.begin(unit_id, "restart")
        self.stop(unit_id)
        self.start(unit_id)

    def stop_all(self) -> None:
        """CLI をすべて停止する。ランチャーの終了時には呼ばない(管理対象は動かし続ける)。"""
        for unit_id in list(self._runs):
            self.stop(unit_id)

    def close(self) -> None:
        """ランチャーの終了処理。計測スレッドを止めるだけで、ユニットには触れない。"""
        self._stop_evt.set()

    def set_monitor(self, unit_id: str, enabled: bool) -> None:
        """メトリクスのモニタ(カスタム型)を手動で切り替える(画面のチェックボックス)。"""
        if self.get(unit_id).kind != "custom":
            raise RuntimeError("カスタム型のユニットだけに使えます")
        self.custom.set_monitor(unit_id, enabled)

    def custom_loop(self) -> None:
        """カスタム型の状態を定期的に取得する(スレッドで動かす)。"""
        self.custom.loop()

    # ---- status & sampling --------------------------------------------
    def status(self, unit_id: str) -> dict:
        if self.get(unit_id).kind == "custom":
            return self.custom.status(unit_id)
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

    def _sample_one(self, run: Run) -> None:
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

    def sampler_loop(self) -> None:
        day = time.strftime("%Y-%m-%d")
        while not self._stop_evt.wait(SAMPLE_INTERVAL):
            # 常駐し続けても古いログが溜まらないよう、日付が変わったら掃除する
            if (today := time.strftime("%Y-%m-%d")) != day:
                day = today
                self.logs.purge()
            with self._lock:
                runs = [r for r in self._runs.values() if r.proc.poll() is None]
            for r in runs:
                self._sample_one(r)

    def _workdir(self, unit_id: str) -> str:
        """起動時と同じ作業フォルダ(cwd。空ならコマンドの親フォルダ)。無ければ RuntimeError。"""
        unit = self.get(unit_id)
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
        if self.get(unit_id).kind == "custom":
            raise RuntimeError("カスタム型のユニットでは、フォルダを開けません")
        d = self._workdir(unit_id)
        before = foreground.snapshot(_EXPLORER_CLASSES)
        # Job Object には入れない(ランチャー終了後もウィンドウを残す)
        os.startfile(d)
        # 既に開いているフォルダは新規ウィンドウにならないので、タイトル(フォルダ名)でも探す
        foreground.front_new_window(
            _EXPLORER_CLASSES, before, title=Path(d).name or None
        )

    def open_terminal(self, unit_id: str) -> None:
        unit = self.get(unit_id)
        if unit.kind == "custom":
            return self._open_custom_terminal(unit)
        d = self._workdir(unit_id)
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
    def _open_custom_terminal(unit: Unit) -> None:
        command = unit.commands.terminal if unit.commands else ""
        if not command:
            raise RuntimeError("ターミナルのコマンドが設定されていません")
        before = foreground.snapshot(_TERMINAL_CLASSES)
        # ssh などのコンソールアプリを直接指定しても見えるよう、新しいコンソールで開く
        # (wt のような GUI アプリなら、コンソールは作られない)
        popen_command(command, creationflags=subprocess.CREATE_NEW_CONSOLE)
        foreground.front_new_window(_TERMINAL_CLASSES, before)

    def read_log(self, unit_id: str, max_bytes: int = 64 * 1024) -> str:
        unit = self.get(unit_id)
        if unit.kind == "custom" and unit.commands and unit.commands.log:
            return self.custom.read_log(unit, max_bytes)
        return self.logs.read_tail(unit_id, max_bytes)
