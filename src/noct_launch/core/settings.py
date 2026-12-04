"""アプリ全体の設定(settings.toml)の読み込みと、雛形の生成。

形式は公開仕様として docs/settings.md に書いてある。変えるときはドキュメントも直すこと。
"""

from __future__ import annotations

import logging
import math
import tomllib
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Settings:
    """settings.toml の [custom](カスタム型の動作)。値はすべて秒。"""

    # 起動・停止・再起動のコマンドのタイムアウト。UAC の承認待ちも含む
    op_timeout: float = 180.0
    # 状態・統計・ログのコマンドのタイムアウト
    check_timeout: float = 10.0
    # 状態・統計を取得する間隔。PowerShell や wsl.exe は起動が重い
    check_interval: float = 5.0
    # 起動・停止コマンドが終わったあと、状態が目的の状態になるまで「起動中」
    # 「停止中」と表示し続ける上限。VM は ps1 が終わってから ssh が通るまでに時間がかかる。
    # 統計のモニタを自動で切り替えるときの「一定時間」にも使う(CustomState の monitor 参照)
    transition_timeout: float = 60.0


def _positive(v: object) -> float | None:
    """設定値として使える数(真偽値でなく、有限で、0 より大きい)なら float、だめなら None。"""
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    return float(v) if math.isfinite(v) and v > 0 else None


def settings_template() -> str:
    """自動生成する settings.toml の中身。全部コメントアウトした既定値(読んでも既定のまま)。"""
    d = Settings()
    return f"""\
# noct-launch の設定。形式と各キーの意味は docs/settings.md を参照。
# このファイルはランチャーの起動時に1回だけ読みます。変えたら再起動してください。
# 変えたいキーの行頭の # を外して、値を書き換えます(値はすべて秒)。

[custom]
# 起動・停止・再起動コマンドのタイムアウト(UAC の承認待ちを含む)
# op_timeout = {d.op_timeout:g}
# 状態・統計・ログコマンドのタイムアウト
# check_timeout = {d.check_timeout:g}
# 状態・統計を取得する間隔
# check_interval = {d.check_interval:g}
# 操作の直後に「起動中」「停止中」と表示し続ける上限(統計のモニタの自動切り替えの時間にも使う)
# transition_timeout = {d.transition_timeout:g}
"""


def ensure_settings_file(path: Path) -> None:
    """settings.toml がなければ、既定値をコメントで書いた雛形を作る。

    あるファイル(空でも)には触れない。作れなくても起動は止めない。
    """
    try:
        with path.open("x", encoding="utf-8", newline="\n") as f:
            f.write(settings_template())
    except FileExistsError:
        pass
    except OSError as e:
        log.warning("%s を作れませんでした(なくても動きます): %s", path, e)


def load_settings(path: Path) -> Settings:
    """settings.toml を読む。ファイルがなければ既定値。

    起動を止めないため、読めない・不正な値は警告を出して既定値で続行する
    (トレイ版では stderr が tray.log に向く)。
    """
    defaults = Settings()
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return defaults
    except OSError as e:
        log.warning("%s を読めないため、既定の設定を使います: %s", path, e)
        return defaults
    try:
        data = tomllib.loads(raw.decode("utf-8-sig"))  # BOM を付けるエディタもあるので
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        log.warning("%s を解釈できないため、既定の設定を使います: %s", path, e)
        return defaults

    for key in data.keys() - {"custom"}:
        log.warning("%s: 未知のセクション [%s] は無視します", path, key)
    section = data.get("custom", {})
    if not isinstance(section, dict):
        log.warning("%s: custom はテーブル([custom])にしてください", path)
        return defaults
    values: dict[str, float] = {}
    for key, v in section.items():
        if key not in defaults.__dataclass_fields__:
            log.warning("%s: 未知のキー custom.%s は無視します", path, key)
        elif (n := _positive(v)) is None:
            log.warning(
                "%s: custom.%s は 0 より大きい数にしてください(%r)。既定値 %s を使います",
                path,
                key,
                v,
                getattr(defaults, key),
            )
        else:
            values[key] = n
    return Settings(**values)
