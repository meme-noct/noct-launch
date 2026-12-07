"""ユニット設定・グループの保存と、種類(CLI / カスタム型)ごとの処理の振り分け。

実行時の状態と操作は種類ごとの担当に任せる: CLI 型は core.cli_unit、カスタム型は
custom.controller。ログファイルは core.logs、ユニット設定の型は core.models にある。
"""

from __future__ import annotations

import json
import math
import threading
import time
from collections.abc import Iterable
from pathlib import Path

from ..custom import templates
from ..custom.controller import CustomUnitController
from . import migrate
from .cli_unit import CliUnitController
from .files import read_user_text, write_json
from .logs import LogStore
from .models import DEFAULT_GROUP, Unit, UnitIn, check_group
from .paths import DataPaths, default_home, read_dotenv
from .settings import ensure_settings_file, load_settings

SAMPLE_INTERVAL = 2.0  # seconds


def prepare_home(home: Path | None = None) -> tuple[DataPaths, dict[str, str]]:
    """データフォルダの場所を決め、.env を読み、旧構成から移す。

    失敗したら HomeError(メッセージは利用者向け)。何度呼んでもよいので、入口(トレイ版)が
    UnitManager より先に呼んで、エラーを利用者に見える形で出せる。
    """
    paths = DataPaths(home or default_home())
    dotenv = read_dotenv(paths)
    migrate.v1_4_migrate_layout(paths)
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    return paths, dotenv


def _coerce_order(v: object) -> float:
    """units.json の order を並べ替え用の数値にする。使えない値は末尾扱い(inf)。"""
    if isinstance(v, bool) or not isinstance(v, int | float):
        return math.inf
    return v if math.isfinite(v) else math.inf


# 別タブで2画面開いている等で、フロントエンドが古い設定に基づいた並べ替えリストを送ってきたときのエラーメッセージ。
# フロント側も定期的に更新されるので、ユーザーには最新のデータでやり直してもらう。
STALE_LIST = (
    "データ更新の衝突を検出したので、並べ替え処理をキャンセルしました"
    "一覧を更新したので、もう一度操作してください"
)


def _check_same_members(current: Iterable[str], wanted: list[str]) -> None:
    """wanted が current を並べ替えただけのもの(過不足・重複なし)でなければ RuntimeError。

    フロントエンド側でのデータの更新間隔（数秒）の間に、
    別のタブなどでユニット設定やグループを追加・削除・リネームし、
    それとは違うタブで並び替えたときに例外になる。

    個人用のツールなので、上記のような状況には滅多にならないはず。
    変な手当てをすると問題が起きたとき追跡困難になるのでエラーにする。
    """
    current = list(current)
    if len(wanted) != len(current) or set(wanted) != set(current):
        raise RuntimeError(STALE_LIST)


class UnitManager:
    def __init__(self, home: Path | None = None) -> None:
        # .env の値。今はここで使うキーがない(NOCT_LAUNCH_HOME は default_home が読む)
        self.paths, self.dotenv = prepare_home(home)
        self.units_file = self.paths.units_file
        # 旧形式(programs.json)からの移行。読み込みより前に行う
        migrate.v1_3_migrate_units_file(self.units_file)
        # グループの並び順(空のグループも含む)。ユニットの所属は units.json の group
        self.groups_file = self.paths.groups_file
        self.logs = LogStore(self.paths.unit_logs_dir)
        self.logs.purge()
        self._lock = threading.RLock()
        self._units: dict[str, Unit] = {}
        self._groups: list[str] = []
        self._stop_evt = threading.Event()
        # CLI 型の実行時の状態
        self.cli_unit = CliUnitController(self.paths.runs_file, self.logs, self.get)
        # ランチャー設定。起動時に1回だけ読む(変えたら再起動が必要)
        # ファイルがなければ、既定値をコメントで書いた雛形を作る
        ensure_settings_file(self.paths.settings_file)
        # カスタム型の実行時の状態
        self.custom_unit = CustomUnitController(
            load_settings(self.paths.settings_file),
            self.logs,
            self.get,
            self.list,
            self._stop_evt,
        )
        # テンプレート定義も同様に、なければ既定のコピー(コメントアウト)を作る
        templates.ensure_user_file(self.paths.templates_file)
        self._load()
        self._load_groups()
        self.cli_unit.restore({p.id for p in self._units.values() if p.kind == "cli"})

    def _ctl(self, unit_id: str) -> CliUnitController | CustomUnitController:
        """ユニットの種類の担当。未知の id なら KeyError。"""
        return self.custom_unit if self.get(unit_id).kind == "custom" else self.cli_unit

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
            ctl = self._ctl(unit_id)
            renaming = body.id != unit_id
            # 変更できるかを先に確かめる(種類の変更などを途中まで適用しないように)
            if renaming:
                self._check_unique(body.id, own=unit_id)
                ctl.check_renamable(unit_id)
            if old.kind != body.kind:
                ctl.check_kind_changeable(unit_id)
            if renaming:
                # 失敗したら(使用中など)元に戻して RuntimeError になる
                self.logs.rename(unit_id, body.id)
            # ここから先は失敗しない
            if old.kind != body.kind:
                # 種類ごとの実行時の状態は引き継がない
                ctl.forget(unit_id)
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
        # 実行時の状態も引き継ぐ(種類を変えたときは forget 済みなので何もしない)
        self.cli_unit.rename(old_id, p.id)
        self.custom_unit.rename(old_id, p.id)
        self._save()

    def reorder(self, ids: list[str], groups: dict[str, str] | None = None) -> None:
        """ids の順に並べ替え、groups(id → グループ名)のユニットを別のグループへ移す。

        ids はすべてのユニットの id を1つずつ含むこと。groups の id とグループは、
        どちらも今あるものであること。そうでなければ(画面の一覧が古い)RuntimeError で、
        何も変えない。表示はグループごとに分けて、グループの中ではこの並びの順に出す。
        """
        groups = {i: check_group(g) for i, g in (groups or {}).items()}
        with self._lock:
            _check_same_members(self._units, ids)
            if not (groups.keys() <= self._units.keys()) or any(
                g not in self._groups for g in groups.values()
            ):
                raise RuntimeError(STALE_LIST)
            self._units = {i: self._units[i] for i in ids}
            for i, g in groups.items():
                if (p := self._units[i]).group != g:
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
        """names の順にグループを並べ替える。

        names はすべてのグループを1つずつ含むこと。そうでなければ(画面の一覧が古い)
        RuntimeError で、何も変えない(reorder と同じ規則)。
        """
        with self._lock:
            _check_same_members(self._groups, names)
            self._groups = list(names)
            self._save()

    def delete(self, unit_id: str) -> None:
        # CLI は止めてから消す(管理できないプロセスを残さない)。カスタム型は
        # 登録を消すだけで、仮想環境には触れない(ランチャーの終了時と同じ)
        if self.get(unit_id).kind == "cli":
            self.cli_unit.stop(unit_id)
        with self._lock:
            self._units.pop(unit_id, None)
            self.cli_unit.forget(unit_id)
            self.custom_unit.forget(unit_id)
            self._save()

    # ---- 操作(種類ごとの担当に振り分ける) ------------------------------------
    def start(self, unit_id: str) -> None:
        self._ctl(unit_id).start(unit_id)

    def stop(self, unit_id: str) -> None:
        self._ctl(unit_id).stop(unit_id)

    def restart(self, unit_id: str) -> None:
        self._ctl(unit_id).restart(unit_id)

    def status(self, unit_id: str) -> dict:
        return self._ctl(unit_id).status(unit_id)

    def read_log(self, unit_id: str, max_bytes: int = 64 * 1024) -> str:
        return self._ctl(unit_id).read_log(unit_id, max_bytes)

    def open_explorer(self, unit_id: str) -> None:
        self._ctl(unit_id).open_explorer(unit_id)

    def open_terminal(self, unit_id: str) -> None:
        self._ctl(unit_id).open_terminal(unit_id)

    def set_monitor(self, unit_id: str, enabled: bool) -> None:
        """メトリクスのモニタ(カスタム型)を手動で切り替える(画面のチェックボックス)。"""
        if self.get(unit_id).kind != "custom":
            raise RuntimeError("カスタム型のユニットだけに使えます")
        self.custom_unit.set_monitor(unit_id, enabled)

    def stop_all(self) -> None:
        """CLI をすべて停止する。ランチャーの終了時には呼ばない(管理対象は動かし続ける)。"""
        self.cli_unit.stop_all()

    def close(self) -> None:
        """ランチャーの終了処理。計測スレッドを止めるだけで、ユニットには触れない。"""
        self._stop_evt.set()

    # ---- 定期処理(スレッドで動かす) ------------------------------------------
    def sampler_loop(self) -> None:
        """実行中の CLI 型ユニットを定期的に計測し、日付が変わったらログを掃除する。"""
        day = time.strftime("%Y-%m-%d")
        while not self._stop_evt.wait(SAMPLE_INTERVAL):
            # 常駐し続けても古いログが溜まらないよう、日付が変わったら掃除する
            if (today := time.strftime("%Y-%m-%d")) != day:
                day = today
                self.logs.purge()
            self.cli_unit.sample_all()

    def custom_loop(self) -> None:
        """カスタム型の状態を定期的に取得する。"""
        self.custom_unit.loop()
