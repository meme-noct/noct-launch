"""カスタム型のユニットの操作(起動・停止・再起動)、状態の取得、メトリクスのモニタ。

コマンドの取り決めは docs/custom-commands.md に書いてある。ユニット設定(Unit)の
保存は UnitManager が持ち、ここは実行時の状態(保存しない)だけを扱う。
"""

from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Callable

from ..core.logs import LogStore, decode_output, write_marker
from ..core.models import Commands, Unit
from ..core.settings import Settings
from ..win import foreground
from ..win.procutil import kill_tree, popen_command
from . import commands
from .commands import CustomState

# 操作のコマンドを起動できなかったときの印(Windows の終了コードは
# 符号なしなので、負の値と重ならない)
_SPAWN_FAILED = -1
# 再起動(停止 → 起動)の途中で、停止を確かめる間隔(秒)
WAIT_POLL_INTERVAL = 2.0
_OP_LABELS = {"start": "起動", "stop": "停止", "restart": "再起動"}


def _plan_steps(c: Commands, op: str) -> list[tuple[str, str]]:
    """操作を (手順名, コマンド) の列にする。"wait-stopped" は停止の確認(コマンドなし)。"""
    if op == "restart" and not c.restart:
        # 再起動コマンドが空なら、停止 → 停止の確認 → 起動。VM の停止は
        # shutdown を送ってすぐ返るので、止まりきる前に起動しないよう確かめる。
        # 状態コマンドがなければ確かめようがないので、確認は飛ばす
        steps = [("stop", c.stop)]
        if c.status:
            steps.append(("wait-stopped", ""))
        steps.append(("start", c.start))
        return steps
    return [(op, getattr(c, op))]


def _error_message(name: str, code: int | None) -> str:
    """操作のコマンドが失敗したときの、画面に出すエラー文。"""
    label = _OP_LABELS[name]
    if code is None:
        return f"{label}コマンドがタイムアウトしました"
    if code == _SPAWN_FAILED:
        return f"{label}コマンドを実行できませんでした"
    return f"{label}コマンドが終了コード {code} で失敗しました"


class CustomUnitController:
    """カスタム型のユニットすべての実行時の状態と、それを動かすスレッド。

    ロックの順序: get_unit / list_units(UnitManager のロックを取る)は、
    self._lock を持ったまま呼ばない。UnitManager はロックを持ったままこちらを呼ぶため。
    """

    def __init__(
        self,
        settings: Settings,
        logs: LogStore,
        get_unit: Callable[[str], Unit],
        list_units: Callable[[], list[Unit]],
        stop_evt: threading.Event,
    ) -> None:
        self.settings = settings
        self._logs = logs
        self._get_unit = get_unit  # 未知の id なら KeyError
        self._list_units = list_units
        self._stop_evt = stop_evt
        self._lock = threading.Lock()  # self._states の出し入れ用
        self._states: dict[str, CustomState] = {}

    # ---- 状態の出し入れ(UnitManager のユニットの編集・削除に合わせる) ------------
    def _get(self, unit_id: str) -> tuple[Unit, CustomState]:
        unit = self._get_unit(unit_id)
        with self._lock:
            if unit_id not in self._states:
                # 登録直後(ランチャーの起動直後を含む)の一定時間は、実行中を確認できたら
                # モニタを有効にする
                self._states[unit_id] = CustomState(
                    startup_until=time.monotonic() + self.settings.transition_timeout
                )
            return unit, self._states[unit_id]

    def state(self, unit_id: str) -> CustomState:
        return self._get(unit_id)[1]

    def is_busy(self, unit_id: str) -> bool:
        """操作(起動・停止・再起動)の実行中か。状態がまだなければ False。"""
        with self._lock:
            st = self._states.get(unit_id)
        return bool(st and st.op)

    def forget(self, unit_id: str) -> None:
        with self._lock:
            self._states.pop(unit_id, None)

    def rename(self, old: str, new: str) -> None:
        with self._lock:
            if old in self._states:
                self._states[new] = self._states.pop(old)

    def check_renamable(self, unit_id: str) -> None:
        """id を変えてよいか。実行中・操作中なら RuntimeError。

        状態コマンドで分かる範囲で確かめる(状態が不明・状態コマンドなしの場合は
        確かめられないので、UI 側で利用者に注意を出す)。
        """
        st = self.status(unit_id)
        if st["busy"]:
            raise RuntimeError("操作の実行中は ID を変更できません")
        if st["state"] in ("running", "starting", "stopping", "restarting"):
            raise RuntimeError(
                "実行中は ID を変更できません。停止してから、もう一度保存してください"
            )

    def check_kind_changeable(self, unit_id: str) -> None:
        """種類を変えてよいか。操作中なら RuntimeError。"""
        if self.is_busy(unit_id):
            raise RuntimeError("操作の実行中は種類を変更できません")

    # ---- 操作 ----------------------------------------------------------
    def start(self, unit_id: str) -> None:
        self.begin(unit_id, "start")

    def stop(self, unit_id: str) -> None:
        self.begin(unit_id, "stop")

    def restart(self, unit_id: str) -> None:
        self.begin(unit_id, "restart")

    def begin(self, unit_id: str, op: str) -> None:
        """起動・停止・再起動をバックグラウンドで始める(VM の起動などは時間がかかる)。"""
        unit, st = self._get(unit_id)
        c = unit.commands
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
            target=self._op, args=(unit_id, unit, st, op), daemon=True
        ).start()

    def _op(self, unit_id: str, unit: Unit, st: CustomState, op: str) -> None:
        """操作の手順を順に実行し、結果を状態に反映する(begin のスレッドで動く)。"""
        c = unit.commands
        assert c is not None
        error = ""
        for name, command in _plan_steps(c, op):
            if name == "wait-stopped":
                if not self._wait_state(unit_id, st, "stopped"):
                    error = "停止を確認できなかったため、起動しませんでした"
                    break
                continue
            code = self._run_logged(unit_id, name, command)
            if code != 0:
                error = _error_message(name, code)
                break
        with st.lock:
            st.op, st.error = None, error
            if not error:
                self._after_op(st, c, op)
        if not error:
            self.check_status(
                unit_id
            )  # 待たずに一度確かめる(既に目的の状態かもしれない)

    def _after_op(self, st: CustomState, c: Commands, op: str) -> None:
        """操作が成功したあとの待ち・モニタの設定。st.lock を持って呼ぶ。"""
        deadline = time.monotonic() + self.settings.transition_timeout
        if c.status:  # 状態コマンドがなければ、確かめられないので待たない
            st.waiting = ("stopped" if op == "stop" else "running", deadline)
        if op == "stop":
            # 停止のあとは、メトリクスが取れなくなったら待たずにモニタを無効にする
            st.stop_pending = True
        else:
            # 起動・再起動のあとは、一定時間内にメトリクスが取れたらモニタを有効にする
            st.stop_pending = False
            st.arm_until = deadline

    def _run_logged(self, unit_id: str, name: str, command: str) -> int | None:
        """操作のコマンドを実行し、出力と終了コードをログに残す。"""
        with self._logs.open_run(unit_id, name, command) as log:
            try:
                proc = popen_command(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except OSError as e:
                write_marker(log, f"起動できませんでした: {e}")
                return _SPAWN_FAILED
            try:
                code = proc.wait(timeout=self.settings.op_timeout)
            except subprocess.TimeoutExpired:
                kill_tree(proc.pid)
                write_marker(log, "タイムアウトしたため強制終了しました")
                return None
            write_marker(log, f"exit code {code}")
            return code

    def _wait_state(self, unit_id: str, st: CustomState, target: str) -> bool:
        """状態が target になるまで(上限 transition_timeout)状態コマンドで確かめる。"""
        end = time.monotonic() + self.settings.transition_timeout
        while True:
            self.check_status(unit_id)
            if st.state == target:
                return True
            if time.monotonic() > end or self._stop_evt.wait(WAIT_POLL_INTERVAL):
                return False

    # ---- 状態・メトリクス・ログのコマンド --------------------------------------
    def _capture(self, st: CustomState, kind: str, command: str) -> tuple | None:
        """状態・メトリクス・ログのコマンドを実行する。同じ種類が実行中なら None(重ねない)。"""
        with st.lock:
            if kind in st.busy:
                return None
            st.busy.add(kind)
        try:
            code, out = commands.run_capture(
                command, self.settings.check_timeout, merge_stderr=kind == "log"
            )
        finally:
            with st.lock:
                st.busy.discard(kind)
        return code, decode_output(out)

    def check_status(self, unit_id: str) -> None:
        """状態コマンドを実行して結果を反映し、続けてメトリクスのモニタを更新する。

        状態コマンドがなければ状態は持たない(バッジも出さない)。
        """
        try:
            unit, st = self._get(unit_id)
        except KeyError:  # 削除された
            return
        assert unit.commands is not None
        if unit.commands.status:
            r = self._capture(st, "status", unit.commands.status)
            if r is None:
                return
            code, text = r
            # 終了コード 0 なら実行中、それ以外なら停止。タイムアウト・起動失敗は不明
            state = (
                "unknown" if code is None else ("running" if code == 0 else "stopped")
            )
            with st.lock:
                st.state, st.detail = state, commands.first_line(text)
                if st.waiting and st.waiting[0] == state:
                    st.waiting = None
        self._check_monitor(unit, st)

    def _check_monitor(self, unit: Unit, st: CustomState) -> None:
        """メトリクスのモニタ(メトリクスコマンドの定期実行)を、取れたかどうかに応じて切り替える。

        有効になる: ランチャーの起動直後(登録直後)の一定時間内に「実行中」を確認したとき /
          起動・再起動のあと一定時間内にメトリクスが取れたとき(一定時間 = transition_timeout)
        無効になる: メトリクスが取れない状態が一定時間続いたとき / 停止のあとにメトリクスが
          取れなくなったとき
        メトリクスが取れた = メトリクスコマンドが成功して値を読めた。状態コマンドがあるときは、
        「実行中」であることも要る(docker stats は止まったコンテナでも 0 で成功するため)。
        """
        c = unit.commands
        assert c is not None
        limit = self.settings.transition_timeout
        now = time.monotonic()
        with st.lock:
            if not c.metrics:
                st.monitor = False
                return
            if c.status and st.state == "running" and now < st.startup_until:
                st.monitor = True
            # モニタが無効でも、起動・再起動の直後はメトリクスを試す(取れたら有効にする)
            if not (st.monitor or now < st.arm_until):
                return
            running = not c.status or st.state == "running"
        cpu = mem = None
        if running:
            r = self._capture(st, "metrics", c.metrics)
            if r is None:  # 前回のメトリクスコマンドがまだ終わっていない
                return
            if r[0] == 0:
                cpu, mem = commands.parse_metrics(r[1])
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

    def set_monitor(self, unit_id: str, enabled: bool) -> None:
        """メトリクスのモニタを手動で切り替える(画面のチェックボックス)。"""
        unit, st = self._get(unit_id)
        if not (unit.commands and unit.commands.metrics):
            raise RuntimeError("メトリクスコマンドが設定されていません")
        with st.lock:
            st.monitor, st.fail_since, st.stop_pending = enabled, None, False
            if not enabled:
                st.arm_until = 0.0  # 起動直後の自動有効化も取り消す
        if enabled:  # 次の定期実行を待たずに、一度取得する
            threading.Thread(
                target=self.check_status, args=(unit_id,), daemon=True
            ).start()

    def loop(self) -> None:
        """状態を定期的に取得する。遅いコマンドが他を待たせないよう、ユニットごとに別スレッドで。"""
        while True:
            ids = [
                p.id
                for p in self._list_units()
                if p.kind == "custom"
                and p.commands
                and (p.commands.status or p.commands.metrics)
            ]
            for unit_id in ids:
                threading.Thread(
                    target=self.check_status, args=(unit_id,), daemon=True
                ).start()
            if self._stop_evt.wait(self.settings.check_interval):
                return

    # ---- フォルダ・ターミナルを開く --------------------------------------------
    def open_explorer(self, unit_id: str) -> None:
        raise RuntimeError("カスタム型のユニットでは、フォルダを開けません")

    def open_terminal(self, unit_id: str) -> None:
        unit = self._get_unit(unit_id)
        command = unit.commands.terminal if unit.commands else ""
        if not command:
            raise RuntimeError("ターミナルのコマンドが設定されていません")
        before = foreground.snapshot(foreground.TERMINAL_CLASSES)
        # ssh などのコンソールアプリを直接指定しても見えるよう、新しいコンソールで開く
        # (wt のような GUI アプリなら、コンソールは作られない)
        popen_command(command, creationflags=subprocess.CREATE_NEW_CONSOLE)
        foreground.front_new_window(foreground.TERMINAL_CLASSES, before)

    def status(self, unit_id: str) -> dict:
        unit, st = self._get(unit_id)
        with st.lock:
            if st.waiting and time.monotonic() > st.waiting[1]:
                st.waiting = None  # 上限を過ぎたら、取得した状態をそのまま出す
            if st.op:
                state = {"start": "starting", "stop": "stopping"}.get(
                    st.op, "restarting"
                )
            elif st.waiting:
                state = "starting" if st.waiting[0] == "running" else "stopping"
            elif not (unit.commands and unit.commands.status):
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

    def read_log(self, unit_id: str, max_bytes: int) -> str:
        """ログコマンドの出力を返す。前回の実行が終わっていなければ、前回の出力を返す。

        ログコマンドがなければ、ユニットログ(操作のコマンドの出力)を返す。
        """
        unit, st = self._get(unit_id)
        if not (unit.commands and unit.commands.log):
            return self._logs.read_tail(unit_id, max_bytes)
        r = self._capture(st, "log", unit.commands.log)
        if r is None:
            return st.last_log
        code, text = r
        if code is None:
            text += "\n===== ログコマンドがタイムアウトしたか、実行できませんでした\n"
        text = text[-max_bytes:]
        st.last_log = text
        return text
