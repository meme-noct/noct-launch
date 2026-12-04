"""子プロセスの補助(win/procutil.py)のテスト: 環境変数と作業フォルダの既定値。"""

import os
import sys
from pathlib import Path

from noct_launch.win.procutil import clean_env, default_cwd


def test_clean_env_removes_own_venv(own_venv):
    """ランチャーの venv の設定が子に漏れて、
    子の python や uv が誤った venv を使うのを防ぐ。
    """
    _, _, other = own_venv
    env = clean_env()
    assert "VIRTUAL_ENV" not in env
    assert env["PATH"] == other
    assert "VIRTUAL_ENV" in os.environ  # ランチャー自身の環境は変えない


def test_clean_env_keeps_other_virtual_env(own_venv, monkeypatch, tmp_path):
    """ランチャーと無関係な VIRTUAL_ENV まで消してしまわないこと。"""
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "another"))
    assert clean_env()["VIRTUAL_ENV"] == str(tmp_path / "another")


def test_clean_env_outside_venv_is_unchanged(own_venv, monkeypatch):
    """venv の外で動かしたときは、環境変数に手を加えないこと。"""
    monkeypatch.setattr(sys, "base_prefix", sys.prefix)
    assert clean_env() == dict(os.environ)


def test_default_cwd_helper(tmp_path):
    """フォルダを確定できないコマンド(PATH 検索や存在しないパス)では、
    作業フォルダを推測しないこと。
    """
    assert default_cwd(f'"{sys.executable}" -x') == str(Path(sys.executable).parent)
    assert default_cwd("python x.py") is None
    assert default_cwd(str(tmp_path / "nope" / "a.exe")) is None
