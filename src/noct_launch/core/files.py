"""データフォルダ以下の設定ファイルの読み書きの定型(BOM の扱い、雛形の作成、壊れない保存)。"""

from __future__ import annotations

import json
import logging
import tomllib
from pathlib import Path

log = logging.getLogger(__name__)

# read_toml が投げる「中身を解釈できない」例外(読めない OSError とは分けて扱える)
TOML_ERRORS = (UnicodeDecodeError, tomllib.TOMLDecodeError)


def read_user_text(path: Path) -> str:
    """利用者が手で編集しうるファイルを読む。

    BOM を付けるエディタもあるので、UTF-8 の BOM 付きも読む(保存するときは付けない)。
    """
    return path.read_bytes().decode("utf-8-sig")


def read_toml(path: Path) -> dict:
    """利用者が編集する TOML を読む。OSError か TOML_ERRORS を投げる。"""
    return tomllib.loads(read_user_text(path))


def write_if_missing(path: Path, text: str) -> None:
    """path がなければ text で作る(設定ファイルの雛形用)。

    あるファイル(空でも)には触れない。作れなくても起動は止めない(警告だけ出す)。
    """
    try:
        with path.open("x", encoding="utf-8", newline="\n") as f:
            f.write(text)
    except FileExistsError:
        pass
    except OSError as e:
        log.warning("%s を作れませんでした(なくても動きます): %s", path, e)


def write_json(path: Path, data: object) -> None:
    """JSON で保存する。書き込み途中で落ちても壊れたファイルが残らないよう、
    一時ファイルから置き換える。
    """
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
