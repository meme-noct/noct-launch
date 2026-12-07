"""ランチャー設定(core/settings.py)のテスト: settings.toml の読み込みと雛形の自動生成。"""

import logging
import re
import tomllib

import pytest
from helpers import write_text

from noct_launch.core.manager import UnitManager
from noct_launch.core.paths import DataPaths
from noct_launch.core.settings import Settings, ensure_settings_file, load_settings


def test_defaults_without_file(tmp_path):
    """設定ファイルがなくても動き、既定値(docs/settings.md)が使われること。"""
    s = load_settings(tmp_path / "settings.toml")
    assert s == Settings(
        op_timeout=180, check_timeout=10, check_interval=5, transition_timeout=60
    )


def test_values_are_read_and_partial_is_ok(tmp_path):
    """書いたキーだけが上書きされ、書かなかったキーは既定値のままであること
    (一部だけ変えたいときに、全部を書かなくてよい)。
    """
    f = tmp_path / "settings.toml"
    f.write_text("[custom]\nop_timeout = 90\ncheck_interval = 2.5\n", encoding="utf-8")
    s = load_settings(f)
    assert (s.op_timeout, s.check_interval) == (90.0, 2.5)
    assert (s.check_timeout, s.transition_timeout) == (10.0, 60.0)


def test_bom_is_accepted(tmp_path):
    """BOM 付きの UTF-8 で保存された settings.toml も読めること。
    BOM を付けるエディタで編集しただけで、設定がすべて黙って既定値に戻るのを防ぐ。
    """
    f = tmp_path / "settings.toml"
    f.write_text("[custom]\nop_timeout = 90\n", encoding="utf-8-sig")
    assert load_settings(f).op_timeout == 90.0


@pytest.mark.parametrize(
    "text",
    [
        "[custom]\nop_timeout = 0\n",
        "[custom]\nop_timeout = -5\n",
        '[custom]\nop_timeout = "60"\n',
        "[custom]\nop_timeout = true\n",
        "[custom]\nop_timeout = inf\n",
        "[custom]\nop_timeout = nan\n",
    ],
)
def test_bad_value_falls_back_with_warning(tmp_path, caplog, text):
    """0 以下・文字列・真偽値・無限大などの不正な値で、ランチャーが起動できなくならず、
    そのキーだけが既定値に戻り、気づけるよう警告が出ること。
    """
    f = tmp_path / "settings.toml"
    f.write_text(text, encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        s = load_settings(f)
    assert s == Settings()
    assert "custom.op_timeout" in caplog.text


def test_bad_value_does_not_discard_other_keys(tmp_path, caplog):
    """あるキーが不正でも、同じファイルの正しいキーは有効なままであること。"""
    f = tmp_path / "settings.toml"
    f.write_text("[custom]\nop_timeout = -1\ncheck_timeout = 3\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        s = load_settings(f)
    assert (s.op_timeout, s.check_timeout) == (180.0, 3.0)


@pytest.mark.parametrize(
    "raw",
    [
        b"[custom\nop_timeout = 1",  # TOML として壊れている
        b"\xff\xfe\x00",  # UTF-8 ではない
        b"custom = 5",  # [custom] がテーブルではない
    ],
)
def test_broken_file_falls_back_to_defaults(tmp_path, caplog, raw):
    """壊れた設定ファイルでも、ランチャーが起動できなくならないこと。"""
    f = tmp_path / "settings.toml"
    f.write_bytes(raw)
    with caplog.at_level(logging.WARNING):
        assert load_settings(f) == Settings()
    assert caplog.text


def test_unknown_keys_and_sections_warn(tmp_path, caplog):
    """キーの打ち間違いを黙って無視せず、気づけるよう警告すること
    (タイムアウトを変えたつもりで変わっていない、を防ぐ)。
    """
    f = tmp_path / "settings.toml"
    f.write_text("[custom]\nop_timout = 5\n[other]\nx = 1\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert load_settings(f) == Settings()
    assert "op_timout" in caplog.text and "[other]" in caplog.text


def test_manager_reads_settings_from_home(tmp_path):
    """データフォルダ(NOCT_LAUNCH_HOME)の settings.toml が UnitManager に反映されること。"""
    write_text(
        DataPaths(tmp_path).settings_file,
        "[custom]\nop_timeout = 7\n",
        encoding="utf-8",
    )
    assert UnitManager(tmp_path).custom_unit.settings.op_timeout == 7.0
    assert UnitManager(tmp_path / "other").custom_unit.settings.op_timeout == 180.0


# ---- 雛形の自動生成 ----------------------------------------------------------


def test_settings_file_is_generated_once(tmp_path):
    """settings.toml がなければ雛形を作り、その雛形は既定値のまま読めること。
    あるファイル(空でも、利用者が書いた内容でも)には触れないこと。
    """
    f = tmp_path / "settings.toml"
    ensure_settings_file(f)
    assert load_settings(f) == Settings()
    data = tomllib.loads(f.read_text(encoding="utf-8"))
    assert data == {"custom": {}}  # 値はすべてコメントアウト
    f.write_text("", encoding="utf-8")
    ensure_settings_file(f)
    assert f.read_text(encoding="utf-8") == ""
    f.write_text("[custom]\nop_timeout = 7\n", encoding="utf-8")
    ensure_settings_file(f)
    assert load_settings(f).op_timeout == 7


def test_settings_template_documents_defaults():
    """雛形に書いた既定値が、Settings の既定値と一致していること(食い違い防止)。"""
    from noct_launch.core.settings import settings_template

    text = settings_template()
    for key, v in Settings().__dict__.items():
        assert re.search(rf"^# {key} = {v:g}$", text, re.MULTILINE), key


def test_manager_creates_settings_file(tmp_path):
    """UnitManager の起動でデータフォルダに settings.toml が作られること。"""
    from noct_launch.core.manager import UnitManager

    UnitManager(tmp_path)
    assert DataPaths(tmp_path).settings_file.exists()
