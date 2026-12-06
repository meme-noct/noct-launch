"""旧形式のデータの移行。

互換のための処理はここに集める(移行が要らなくなったら、このモジュールごと消せるように)。
移行の内容は docs/design.md の「データの移行」に書いてある。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from .files import read_user_text, write_json

log = logging.getLogger(__name__)

# ユニット設定の旧ファイル名(units.json の前の名前)
LEGACY_UNITS_FILE = "programs.json"
# 改名したカスタム型のコマンドのキー(旧 → 新)
RENAMED_COMMAND_KEYS = {"stats": "metrics"}


def migrate_units_file(units_file: Path) -> None:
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
