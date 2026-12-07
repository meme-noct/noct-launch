"""ランチャー設定(settings.toml)の読み込みと、雛形の生成。"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from pathlib import Path

from .files import TOML_ERRORS, read_toml, write_if_missing

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Settings:
    """settings.toml の [custom](カスタム型の動作)。値はすべて秒。"""

    # 起動・停止・再起動のコマンドのタイムアウト。UAC の承認待ちも含む
    op_timeout: float = 180.0
    # 状態・メトリクス・ログのコマンドのタイムアウト
    check_timeout: float = 10.0
    # 状態・メトリクスを取得する間隔。PowerShell や wsl.exe は起動が重い
    check_interval: float = 5.0
    # 起動・停止コマンドが終わったあと、状態が目的の状態になるまで「起動中」
    # 「停止中」と表示し続ける上限。VM は ps1 が終わってから ssh が通るまでに時間がかかる。
    # メトリクスのモニタを自動で切り替えるときの「一定時間」にも使う(CustomState の monitor 参照)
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
# noct-launch 全体の設定
# このファイルはランチャーの起動時に1回だけ読み込まれます。
# 設定したいキーの行頭の # を外してください(値はすべて秒)。

# カスタム型の待ち時間の設定
# (CLI型ユニットの待ち時間には反映されません. 起動・終了に時間がかかる仮想環境向けです)
[custom]
# 起動・停止・再起動コマンドのタイムアウト(UAC の承認待ちを含む。デフォルト: 180秒)
# op_timeout = {d.op_timeout:g}
# 状態・メトリクス・ログコマンドのタイムアウト(デフォルト: 10秒)
# check_timeout = {d.check_timeout:g}
# 状態・メトリクスを取得する間隔(デフォルト: 5秒)
# check_interval = {d.check_interval:g}
# 起動・停止ボタンを押したあと、タイムアウトして状態「不明」になるまでの猶予(デフォルト: 60秒)
# また、メトリクスモニタがタイムアウトして無効化されるまでの猶予
# transition_timeout = {d.transition_timeout:g}
"""


def ensure_settings_file(path: Path) -> None:
    """settings.toml がなければ、既定値をコメントで書いた雛形を作る。

    あるファイル(空でも)には触れない。作れなくても起動は止めない。
    """
    write_if_missing(path, settings_template())


def load_settings(path: Path) -> Settings:
    """settings.toml を読む。ファイルがなければ既定値。

    起動を止めないため、読めない・不正な値は警告を出して既定値で続行する
    (トレイ版では stderr が tray.log に向く)。
    """
    defaults = Settings()
    try:
        data = read_toml(path)
    except FileNotFoundError:
        return defaults
    except OSError as e:
        log.warning("%s を読めないため、既定の設定を使います: %s", path, e)
        return defaults
    except TOML_ERRORS as e:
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
