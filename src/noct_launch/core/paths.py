"""データフォルダ(NOCT_LAUNCH_HOME)の場所と、その中のファイルの配置、.env の読み込み。

データフォルダ内のパスは、ここ以外で組み立てない(フォルダ構造を1か所で変えられるように)。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import platformdirs
from dotenv import dotenv_values

HOME_ENV = "NOCT_LAUNCH_HOME"
APP_NAME = "noct-launch"
# src/noct_launch/core/paths.py の3つ上のフォルダがリポジトリのルートであると仮定している。
# 配布形態が変わった場合はロジックを見直す必要がある。
REPO_ROOT = Path(__file__).resolve().parents[3]


class HomeError(RuntimeError):
    """データフォルダのロケーション設定エラー(.envや環境変数の入力ミス、旧構成からの移行の失敗など)。

    メッセージはエンドユーザーにそのまま表示される。
    """


@dataclass(frozen=True)
class DataPaths:
    """データフォルダ内の各ファイルのパス。

    - `config/`: 設定ファイル(エンドユーザーが入力するもの・UI で編集するもの
    - `log/`: ログ
    - 上記以外の、実行中に日常的に書き換わるデータは直下に置く
    """

    home: Path

    @property
    def config_dir(self) -> Path:
        return self.home / "config"

    @property
    def log_dir(self) -> Path:
        return self.home / "log"

    # ---- config/ ----
    @property
    def units_file(self) -> Path:
        return self.config_dir / "units.json"

    @property
    def groups_file(self) -> Path:
        return self.config_dir / "groups.json"

    @property
    def settings_file(self) -> Path:
        return self.config_dir / "settings.toml"

    @property
    def templates_file(self) -> Path:
        return self.config_dir / "custom-templates.toml"

    # ---- 直下 ----
    @property
    def runs_file(self) -> Path:
        return self.home / "runs.json"

    # ---- log/ ----
    @property
    def unit_logs_dir(self) -> Path:
        return self.log_dir / "units"

    @property
    def operations_log(self) -> Path:
        return self.log_dir / "operations.log"

    @property
    def denied_log(self) -> Path:
        return self.log_dir / "denied.log"

    @property
    def tray_log(self) -> Path:
        return self.log_dir / "tray.log"


def _repo_dotenv() -> Path:
    return REPO_ROOT / ".env"


def _read_dotenv(path: Path) -> dict[str, str]:
    """.env の値を読む。os.environ には入れない
    (慣例的に機密情報が入りやすいファイルなので、ユニットの子プロセスに引き継がせない)。
    値のないキーと空の値は、未定義の扱い。
    """
    # BOM を付けるエディタもあるので utf-8-sig(files.read_user_text と同じ扱い)。
    # ${VAR} の展開はしない(書いたとおりの値にする)
    values = dotenv_values(path, encoding="utf-8-sig", interpolate=False)
    return {k: v for k, v in values.items() if v}


def default_home() -> Path:
    """データフォルダの場所。優先順は 環境変数 → リポジトリのルートの .env → OS 標準の場所。

    .env の相対パスは、その .env のフォルダを基準に解決する。
    環境変数に相対パスが入っていた場合は HomeError。
    """
    if value := os.environ.get(HOME_ENV):
        if not Path(value).is_absolute():
            raise HomeError(
                f"環境変数 {HOME_ENV} は絶対パスで書いてください(現在の値: {value})"
            )
        return Path(value)
    if value := read_dotenv().get(HOME_ENV):
        return _repo_dotenv().parent / value
    return Path(platformdirs.user_data_dir(APP_NAME, appauthor=False))


def read_dotenv() -> dict[str, str]:
    """リポジトリのルートの .env の値(なければ空)。データフォルダ側の .env は読まない。"""
    path = _repo_dotenv()
    if not path.is_file():
        return {}
    return _read_dotenv(path)
