"""アプリ全体の設定(settings.toml)の読み込みと、設定値が動作に効くことのテスト。"""

import logging

import pytest
from conftest import PY, wait_until

from noct_launch.manager import Manager
from noct_launch.models import Commands, ProgramIn
from noct_launch.settings import Settings, load_settings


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
    """データフォルダ(NOCT_LAUNCH_HOME)の settings.toml が Manager に反映されること。"""
    (tmp_path / "settings.toml").write_text(
        "[custom]\nop_timeout = 7\n", encoding="utf-8"
    )
    assert Manager(tmp_path).custom.settings.op_timeout == 7.0
    assert Manager(tmp_path / "other").custom.settings.op_timeout == 180.0


def test_op_timeout_kills_hung_operation(tmp_path):
    """設定した op_timeout を過ぎた起動コマンドが打ち切られ、
    失敗として一覧に出て、固まったプロセスが残らないこと。
    """
    (tmp_path / "settings.toml").write_text(
        "[custom]\nop_timeout = 0.5\n", encoding="utf-8"
    )
    m = Manager(tmp_path)
    hang = f'{PY} -c "import time; time.sleep(60)"'
    ok = f'{PY} -c "pass"'
    p = m.create(
        ProgramIn(
            id="vm",
            name="vm",
            kind="custom",
            commands=Commands(start=hang, stop=ok, status=ok),
        )
    )
    m.start(p.id)
    st = wait_until(lambda: (s := m.status(p.id))["busy"] is False and s, timeout=10)
    assert "タイムアウト" in st["error"]
    assert "強制終了" in m.read_log(p.id)
