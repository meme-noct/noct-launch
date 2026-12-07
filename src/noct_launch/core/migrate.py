"""旧形式のデータの移行。

互換のための処理はここに集める(移行が要らなくなったら、このモジュールごと消せるように)。
移行の内容は docs/design.md の「データの移行」に書いてある。

マイグレーションメソッドについては、メソッド名の頭に次期マイナーバージョン(タグ)候補を添える。
仕様変更がいつ行われたのか、あとから辿りやすくしておく。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import psutil

from .cli_unit import CREATE_TIME_TOLERANCE
from .files import read_user_text, write_json
from .models import RENAMED_COMMAND_KEYS
from .paths import DataPaths, HomeError

log = logging.getLogger(__name__)

# ユニット設定の旧ファイル名(units.json の前の名前)
LEGACY_UNITS_FILE = "programs.json"


def v1_4_migrate_layout(paths: DataPaths) -> None:
    """旧構成(すべてデータフォルダの直下)のファイルを、config/ と log/ に移す。

    移すものがなければ何もしない。次の場合は何も移さずに HomeError を投げる。
    - 実行中の CLI 型ユニットがある(子がユニットログを開いたままなので、移せない)
    - 移行先に同じ名前のものがある(どちらが正しいか分からないので、上書きしない)
    途中で失敗した場合は、移し終えたものはそのまま残る。次の起動で残りを移す。
    """
    moves = _layout_moves(paths)
    if not moves:
        return
    if running := _running_cli_units(paths.runs_file):
        raise HomeError(
            "データフォルダを新しい構成に移行するため、実行中の CLI 型ユニットを"
            "すべて停止してから、もう一度起動してください"
            "(プロセスを終了するか、更新前のランチャーで停止させてください): "
            + ", ".join(running)
        )
    if clash := [str(dst) for _, dst in moves if dst.exists()]:
        raise HomeError(
            "データフォルダを新しい構成に移行できません。"
            "移行先に同じ名前のフォルダがあります。どちらを残すか決めて、"
            "片方を消してから、もう一度起動してください: " + ", ".join(clash)
        )
    for src, dst in moves:
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dst)
        except OSError as e:
            raise HomeError(
                f"データフォルダを新しい構成に移行する途中で失敗しました({src} → {dst}): "
                f"{e.strerror or e}。原因を取り除いてから、もう一度起動してください"
            ) from e
        log.info("%s を %s に移しました", src, dst)


def _layout_moves(paths: DataPaths) -> list[tuple[Path, Path]]:
    """旧構成のうち、今あるものの (移行元, 移行先)。ユニットログ(使用中だと失敗する)を先頭にする。"""
    home = paths.home
    moves = [
        (home / "logs", paths.unit_logs_dir),
        (home / "units.json", paths.units_file),
        (home / "groups.json", paths.groups_file),
        (home / "settings.toml", paths.settings_file),
        (home / "custom-templates.toml", paths.templates_file),
        # さらに古い programs.json も config/ に移せば、続く v1_3_migrate_units_file が移行する
        (home / LEGACY_UNITS_FILE, paths.config_dir / LEGACY_UNITS_FILE),
        (
            home / f"{LEGACY_UNITS_FILE}.bak",
            paths.config_dir / f"{LEGACY_UNITS_FILE}.bak",
        ),
        (home / "tray.log", paths.tray_log),
    ]
    # 操作ログ・拒否ログは、ローテーションした世代(.1 など)も移す
    for name in (paths.operations_log.name, paths.denied_log.name):
        moves += [(p, paths.log_dir / p.name) for p in sorted(home.glob(f"{name}*"))]
    return [(src, dst) for src, dst in moves if src.exists()]


def _running_cli_units(runs_file: Path) -> list[str]:
    """実行情報のうち、今も動いているもの(PID と作成時刻が一致)を「id(PID n)」で返す。

    判定は CliUnitController.restore と同じ。実行情報が読めなければ、再接続もされないので
    実行中のものはない扱い。
    """
    try:
        data = json.loads(runs_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    running = []
    for unit_id, rec in data.items():
        try:
            pid, create_time = int(rec["pid"]), float(rec["create_time"])
            actual = psutil.Process(pid).create_time()
        except (KeyError, TypeError, ValueError, psutil.Error):
            continue
        if abs(actual - create_time) <= CREATE_TIME_TOLERANCE:
            running.append(f"{unit_id}(PID {pid})")
    return running


def v1_3_migrate_units_file(units_file: Path) -> None:
    """旧ファイル(programs.json)があれば units.json に移し、旧ファイルは .bak に改名する。

    units.json が既にあれば何もしない(旧ファイルにも触れない)。移すときに、
    改名したコマンドのキーも書き換える。旧ファイルが JSON として読めなければ
    ValueError を投げ、どちらのファイルにも触れない(読めない設定を黙って捨てないため)。
    """
    old = units_file.with_name(LEGACY_UNITS_FILE)
    if units_file.exists() or not old.exists():
        return
    data = json.loads(read_user_text(old))
    if isinstance(data, list):
        data = [_rename_command_keys(d) for d in data]
    # 先に新しいファイルを書く。途中で落ちても、旧ファイルが残っていれば次の起動でやり直せる
    write_json(units_file, data)
    old.replace(old.with_name(old.name + ".bak"))
    log.info("%s を %s に移行しました", old.name, units_file.name)


def _rename_command_keys(d: object) -> object:
    """1ユニット分の commands の旧キーを新キーにする。新キーが既にあれば新キーを優先する。"""
    if not isinstance(d, dict) or not isinstance(d.get("commands"), dict):
        return d
    cmds = dict(d["commands"])
    for old, new in RENAMED_COMMAND_KEYS.items():
        if old in cmds:
            cmds.setdefault(new, cmds.pop(old))
    return {**d, "commands": cmds}
