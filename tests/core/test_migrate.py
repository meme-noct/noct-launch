"""旧形式のデータの移行(core/migrate.py)のテスト: programs.json → units.json、stats → metrics、
旧構成(すべて直下)→ config/・log/。
"""

import json
import os

import psutil
import pytest
from helpers import write_text

from noct_launch.core.manager import UnitManager
from noct_launch.core.migrate import v1_3_migrate_units_file
from noct_launch.core.paths import DataPaths, HomeError

OLD_CUSTOM = {
    "id": "vm",
    "name": "vm",
    "kind": "custom",
    "commands": {"start": "s", "stats": "m"},
}
OLD_CLI = {"id": "web", "name": "web", "command": "x"}


def _write_old(home, data, encoding="utf-8") -> None:
    text = data if isinstance(data, str) else json.dumps(data)
    (home / "programs.json").write_text(text, encoding=encoding)


def test_old_file_is_migrated_and_kept_as_backup(tmp_path):
    """旧版の利用者が新しい版を起動しただけで、ユニットとメトリクスコマンドが
    そのまま引き継がれること。旧ファイルは .bak として残し、戻せるようにする。
    programs.json の頃はデータフォルダの直下にあったので、構成の移行と続けて行えること。
    """
    _write_old(tmp_path, [OLD_CLI, OLD_CUSTOM])
    m = UnitManager(tmp_path)
    config = DataPaths(tmp_path).config_dir
    assert [u.id for u in m.list()] == ["web", "vm"]
    assert m.get("vm").commands.metrics == "m"
    assert not (tmp_path / "programs.json").exists()
    assert not (config / "programs.json").exists()
    assert json.loads((config / "programs.json.bak").read_text(encoding="utf-8")) == [
        OLD_CLI,
        OLD_CUSTOM,
    ]
    saved = json.loads(DataPaths(tmp_path).units_file.read_text(encoding="utf-8"))
    assert saved[1]["commands"] == {"start": "s", "metrics": "m"}


def test_existing_units_file_wins(tmp_path):
    """units.json が既にあれば移行しないこと。移行後に古い版で programs.json が
    作り直されても、新しい版の設定を上書きしない。
    """
    paths = DataPaths(tmp_path)
    write_text(paths.units_file, json.dumps([OLD_CLI]))
    _write_old(paths.config_dir, [OLD_CUSTOM])
    assert [u.id for u in UnitManager(tmp_path).list()] == ["web"]
    assert (paths.config_dir / "programs.json").exists()


def test_new_metrics_key_wins_over_old(tmp_path):
    """手で両方のキーを書いていた場合は、新しいキーの値を残すこと。"""
    cmds = {"stats": "old", "metrics": "new"}
    _write_old(tmp_path, [{**OLD_CUSTOM, "commands": cmds}])
    v1_3_migrate_units_file(tmp_path / "units.json")
    saved = json.loads((tmp_path / "units.json").read_text(encoding="utf-8"))
    assert saved[0]["commands"] == {"metrics": "new"}


def test_old_file_with_bom_is_migrated(tmp_path):
    """手で編集して BOM 付きで保存された旧ファイルも移行できること。"""
    _write_old(tmp_path, [OLD_CLI], encoding="utf-8-sig")
    assert [u.id for u in UnitManager(tmp_path).list()] == ["web"]


def test_broken_old_file_is_left_untouched(tmp_path):
    """読めない旧ファイルを移行したことにして捨てないこと(起動を止めて、利用者が
    直せるようにファイルをそのまま残す)。HomeError にするのは、入口(特にコンソールの
    ないトレイ版)で利用者に見える形で知らせるため。
    """
    _write_old(tmp_path, "not json")
    with pytest.raises(HomeError, match="programs.json"):
        v1_3_migrate_units_file(tmp_path / "units.json")
    assert (tmp_path / "programs.json").read_text(encoding="utf-8") == "not json"
    assert not (tmp_path / "units.json").exists()


# ---- 旧構成(すべて直下)→ config/・log/ ----------------------------------------

OLD_LAYOUT = {
    "units.json": json.dumps([OLD_CLI]),
    "groups.json": json.dumps(["Default"]),
    "settings.toml": "[custom]\nop_timeout = 7\n",
    "custom-templates.toml": "# mine\n",
    "operations.log": "op\n",
    "operations.log.1": "op1\n",
    "denied.log": "denied\n",
    "tray.log": "tray\n",
    "logs/web.2026-12-01_000000.log": "unit log\n",
}


def _write_old_layout(home) -> None:
    for name, text in OLD_LAYOUT.items():
        write_text(home / name, text)


def test_old_layout_is_moved(tmp_path):
    """旧構成のデータフォルダのまま新しい版を起動しても、設定・ログを引き継げること。
    移し忘れたファイルが直下に残ると、設定が効かない・ログが消えないなどの食い違いになる。
    """
    _write_old_layout(tmp_path)
    write_text(tmp_path / "runs.json", "{}")
    m = UnitManager(tmp_path)
    paths = DataPaths(tmp_path)
    assert [u.id for u in m.list()] == ["web"]
    assert m.custom_unit.settings.op_timeout == 7.0
    assert "unit log" in m.read_log("web")
    assert paths.templates_file.read_text(encoding="utf-8") == "# mine\n"
    assert (paths.log_dir / "operations.log.1").read_text(encoding="utf-8") == "op1\n"
    assert paths.tray_log.read_text(encoding="utf-8") == "tray\n"
    # 直下に残るのは、実行中に書き換わる runs.json と、新しい構成のフォルダだけ
    assert sorted(p.name for p in tmp_path.iterdir()) == ["config", "log", "runs.json"]


def test_old_layout_is_not_moved_while_cli_unit_running(tmp_path):
    """実行中の CLI 型ユニットがあれば、何も移さずに起動を止めること。
    子がユニットログを開いたままなので途中で失敗し、設定とログが新旧に分かれて残るのを防ぐ。
    止めるべきユニットが分かるよう、メッセージに id と PID を出す。
    """
    _write_old_layout(tmp_path)
    me = psutil.Process(os.getpid())
    runs = {"web": {"pid": me.pid, "create_time": me.create_time(), "started_at": 0}}
    write_text(tmp_path / "runs.json", json.dumps(runs))
    with pytest.raises(HomeError, match=rf"web\(PID {me.pid}\)"):
        UnitManager(tmp_path)
    assert all((tmp_path / name).exists() for name in OLD_LAYOUT)
    assert not DataPaths(tmp_path).config_dir.exists()


def test_old_layout_is_not_moved_over_existing_file(tmp_path):
    """移し先に同じ名前のファイルがあれば、上書きせず、何も移さずに起動を止めること
    (どちらが正しい設定か分からないので、利用者に決めてもらう)。
    """
    _write_old_layout(tmp_path)
    paths = DataPaths(tmp_path)
    write_text(paths.units_file, "[]")
    with pytest.raises(HomeError, match="units.json"):
        UnitManager(tmp_path)
    assert all((tmp_path / name).exists() for name in OLD_LAYOUT)
    assert paths.units_file.read_text(encoding="utf-8") == "[]"


def test_old_layout_move_resumes_after_partial_move(tmp_path):
    """途中で失敗して一部だけ移した状態からでも、次の起動で残りを移せること
    (移し終えたものを「移し先にある」として止めない)。
    """
    _write_old_layout(tmp_path)
    paths = DataPaths(tmp_path)
    paths.log_dir.mkdir()
    (tmp_path / "logs").rename(paths.unit_logs_dir)
    m = UnitManager(tmp_path)
    assert [u.id for u in m.list()] == ["web"]
    assert "unit log" in m.read_log("web")
    assert not (tmp_path / "units.json").exists()
