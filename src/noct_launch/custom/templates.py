"""カスタム型のテンプレート(編集画面の入力補助)の読み込み。

既定のテンプレート(default_templates.toml)と、利用者のファイル(custom-templates.toml)を
id 単位で合わせて、UI に渡す。形式は docs/custom-templates.md に書いてある。
変えるときはドキュメントと default_templates.toml も直すこと。

テンプレートは入力補助なので、どれを使ったかは保存しない。プレースホルダの置換と
値の検証(pattern)は、ブラウザ(static/index.html)が行う。
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from ..core.files import TOML_ERRORS, read_toml, write_if_missing
from ..core.migrate import RENAMED_COMMAND_KEYS
from ..core.models import COMMAND_KEYS

DEFAULT_FILE = Path(__file__).parent / "default_templates.toml"

NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# コマンド中のプレースホルダ。{{.State.Status}} のような他の記法は対象外
USE_RE = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}")

_TEMPLATE_KEYS = {"id", "label", "placeholder", "commands"}
_PLACEHOLDER_KEYS = {
    "name",
    "label",
    "default",
    "example",
    "pattern",
    "error",
    "required",
}

log = logging.getLogger(__name__)


def _read(path: Path, warnings: list[str]) -> list[object]:
    """TOML を読んで [[template]] の配列を返す。読めなければ警告して空。"""
    try:
        data = read_toml(path)
    except FileNotFoundError:
        return []
    except (OSError, *TOML_ERRORS) as e:
        warnings.append(f"{path.name} を読めないため無視します: {e}")
        return []
    for key in data.keys() - {"template"}:
        warnings.append(f"{path.name}: 未知のセクション {key} は無視します")
    items = data.get("template", [])
    if not isinstance(items, list):
        warnings.append(f"{path.name}: template は [[template]] の配列にしてください")
        return []
    return items


def _str(d: dict, key: str, where: str, warnings: list[str]) -> str | None:
    v = d.get(key)
    if v is None:
        return None
    if not isinstance(v, str):
        warnings.append(f"{where}: {key} は文字列にしてください")
        return None
    return v


def _placeholder(raw: object, where: str, warnings: list[str]) -> dict | None:
    if not isinstance(raw, dict):
        warnings.append(
            f"{where}: placeholder は [[template.placeholder]] のテーブルにしてください"
        )
        return None
    name = raw.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        warnings.append(
            f"{where}: placeholder の name は英数字と _ だけにしてください({name!r})"
        )
        return None
    where = f"{where} {name}"
    for key in raw.keys() - _PLACEHOLDER_KEYS:
        warnings.append(f"{where}: 未知のキー {key} は無視します")
    out = {"name": name, "label": _str(raw, "label", where, warnings) or name}
    for key in ("default", "example", "pattern", "error"):
        if (v := _str(raw, key, where, warnings)) is not None:
            out[key] = v
    required = raw.get("required", True)
    if not isinstance(required, bool):
        warnings.append(
            f"{where}: required は true / false にしてください。true として扱います"
        )
        required = True
    out["required"] = required
    return out


def _placeholders(raw: object, where: str, warnings: list[str]) -> list[dict]:
    """placeholder の一覧を検証する。不正なもの・名前が重複した後のものは除く。"""
    phs: list[dict] = []
    for r in raw if isinstance(raw, list) else []:
        if (ph := _placeholder(r, where, warnings)) is None:
            continue
        if any(p["name"] == ph["name"] for p in phs):
            warnings.append(
                f"{where}: placeholder {ph['name']} が重複しています。後のものは無視します"
            )
            continue
        phs.append(ph)
    return phs


def _commands(raw: object, where: str, warnings: list[str]) -> dict[str, str] | None:
    """commands を検証する。テーブルでない・使えるコマンドが1つもなければ None。"""
    if not isinstance(raw, dict):
        warnings.append(
            f"{where}: commands は [template.commands] のテーブルにしてください"
        )
        return None
    cmds: dict[str, str] = {}
    for key, v in raw.items():
        if key in RENAMED_COMMAND_KEYS:
            # 利用者が書くファイルなので読み替えず、書き換えを促す
            warnings.append(
                f"{where}: コマンド {key} は {RENAMED_COMMAND_KEYS[key]} に改名されました。"
                f"キーを {RENAMED_COMMAND_KEYS[key]} に書き換えてください(この値は無視します)"
            )
        elif key not in COMMAND_KEYS:
            warnings.append(f"{where}: 未知のコマンド {key} は無視します")
        elif not isinstance(v, str):
            warnings.append(f"{where}: コマンド {key} は文字列にしてください")
        else:
            cmds[key] = v
    if not any(v.strip() for v in cmds.values()):
        warnings.append(f"{where}: コマンドが1つもないため無視します")
        return None
    return cmds


def _template(raw: object, source: str, warnings: list[str]) -> dict | None:
    """1件分を検証して整える。使えなければ警告して None。"""
    if not isinstance(raw, dict):
        warnings.append(f"{source}: template は [[template]] のテーブルにしてください")
        return None
    tid = raw.get("id")
    if not isinstance(tid, str) or not tid.strip():
        warnings.append(f"{source}: id がない template は無視します")
        return None
    where = f"{source}: テンプレート {tid}"
    for key in raw.keys() - _TEMPLATE_KEYS:
        warnings.append(f"{where}: 未知のキー {key} は無視します")

    phs = _placeholders(raw.get("placeholder", []), where, warnings)
    cmds = _commands(raw.get("commands", {}), where, warnings)
    if cmds is None:
        return None

    # 宣言していない {{名前}} は置換されない。打ち間違いに気づけるよう警告する
    declared = {p["name"] for p in phs}
    for key, v in cmds.items():
        for name in sorted(set(USE_RE.findall(v)) - declared):
            warnings.append(
                f"{where}: {key} の {{{{{name}}}}} は placeholder に宣言がないため、置換されません"
            )

    return {
        "id": tid,
        "label": _str(raw, "label", where, warnings) or tid,
        "placeholders": phs,
        "commands": {k: cmds.get(k, "") for k in COMMAND_KEYS},
    }


_USER_HEADER = """\
# カスタム型のテンプレート(利用者用)。形式は docs/custom-templates.md を参照。
# 追加・編集画面を開くたびに読み直します(再起動は不要)。
#
# 下は同梱の既定テンプレートのコピーで、すべてコメントアウトしてあります。
# 変えたいもの(または見本にしたいもの)の行頭の # を外して書き換えてください。
# 同じ id は、このファイルのものが丸ごと優先されます。コメントアウトしたままなら、
# ランチャーの更新による既定の変更がそのまま反映されます。

"""


def ensure_user_file(path: Path) -> None:
    """custom-templates.toml がなければ、既定をコメントアウトしたコピーを作る。

    あるファイル(空でも)には触れない。作れなくても起動は止めない。
    """
    body = "".join(
        ("# " + line if line.strip() else "#") + "\n"
        for line in DEFAULT_FILE.read_text(encoding="utf-8").splitlines()
    )
    write_if_missing(path, _USER_HEADER + body)


def load_templates(user_file: Path) -> tuple[list[dict], list[str]]:
    """(テンプレートの一覧, 警告) を返す。

    既定のあとに利用者のファイルを合わせる。同じ id は利用者のもので丸ごと置き換え
    (順序は既定の位置のまま)、新しい id は末尾に足す。利用者のファイルが読めない・
    一部が不正でも、既定と他のテンプレートは使える(警告は UI と log に出す)。
    """
    warnings: list[str] = []
    merged: dict[str, dict] = {}
    for path in (DEFAULT_FILE, user_file):
        for raw in _read(path, warnings):
            if (t := _template(raw, path.name, warnings)) is not None:
                merged[t["id"]] = t
    for w in warnings:
        log.warning("%s", w)
    return list(merged.values()), warnings
