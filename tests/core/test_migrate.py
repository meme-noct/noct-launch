"""旧形式のデータの移行(core/migrate.py)のテスト: programs.json → units.json、stats → metrics。"""

import json

import pytest

from noct_launch.core.manager import UnitManager
from noct_launch.core.migrate import migrate_units_file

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
    """
    _write_old(tmp_path, [OLD_CLI, OLD_CUSTOM])
    m = UnitManager(tmp_path)
    assert [u.id for u in m.list()] == ["web", "vm"]
    assert m.get("vm").commands.metrics == "m"
    assert not (tmp_path / "programs.json").exists()
    assert json.loads((tmp_path / "programs.json.bak").read_text(encoding="utf-8")) == [
        OLD_CLI,
        OLD_CUSTOM,
    ]
    saved = json.loads((tmp_path / "units.json").read_text(encoding="utf-8"))
    assert saved[1]["commands"] == {"start": "s", "metrics": "m"}


def test_existing_units_file_wins(tmp_path):
    """units.json が既にあれば移行しないこと。移行後に古い版で programs.json が
    作り直されても、新しい版の設定を上書きしない。
    """
    (tmp_path / "units.json").write_text(json.dumps([OLD_CLI]), encoding="utf-8")
    _write_old(tmp_path, [OLD_CUSTOM])
    assert [u.id for u in UnitManager(tmp_path).list()] == ["web"]
    assert (tmp_path / "programs.json").exists()


def test_new_metrics_key_wins_over_old(tmp_path):
    """手で両方のキーを書いていた場合は、新しいキーの値を残すこと。"""
    cmds = {"stats": "old", "metrics": "new"}
    _write_old(tmp_path, [{**OLD_CUSTOM, "commands": cmds}])
    migrate_units_file(tmp_path / "units.json")
    saved = json.loads((tmp_path / "units.json").read_text(encoding="utf-8"))
    assert saved[0]["commands"] == {"metrics": "new"}


def test_old_file_with_bom_is_migrated(tmp_path):
    """手で編集して BOM 付きで保存された旧ファイルも移行できること。"""
    _write_old(tmp_path, [OLD_CLI], encoding="utf-8-sig")
    assert [u.id for u in UnitManager(tmp_path).list()] == ["web"]


def test_broken_old_file_is_left_untouched(tmp_path):
    """読めない旧ファイルを移行したことにして捨てないこと(起動を止めて、利用者が
    直せるようにファイルをそのまま残す。移行前の版と同じ扱い)。
    """
    _write_old(tmp_path, "not json")
    with pytest.raises(ValueError):
        migrate_units_file(tmp_path / "units.json")
    assert (tmp_path / "programs.json").read_text(encoding="utf-8") == "not json"
    assert not (tmp_path / "units.json").exists()
