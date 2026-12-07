"""データフォルダ(NOCT_LAUNCH_HOME)の場所と、その中のファイルの配置。

データフォルダ内のパスは、ここ以外で組み立てない(フォルダ構造を1か所で変えられるように)。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def default_home() -> Path:
    # 既定はリポジトリ直下の data/(src/noct_launch/core/paths.py の3つ上がリポジトリ)
    return Path(
        os.environ.get("NOCT_LAUNCH_HOME", Path(__file__).resolve().parents[3] / "data")
    )


@dataclass(frozen=True)
class DataPaths:
    """データフォルダ内の各ファイルのパス。"""

    home: Path

    @property
    def units_file(self) -> Path:
        return self.home / "units.json"

    @property
    def groups_file(self) -> Path:
        return self.home / "groups.json"

    @property
    def settings_file(self) -> Path:
        return self.home / "settings.toml"

    @property
    def templates_file(self) -> Path:
        return self.home / "custom-templates.toml"

    @property
    def runs_file(self) -> Path:
        return self.home / "runs.json"

    @property
    def unit_logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def operations_log(self) -> Path:
        return self.home / "operations.log"

    @property
    def denied_log(self) -> Path:
        return self.home / "denied.log"

    @property
    def tray_log(self) -> Path:
        return self.home / "tray.log"
