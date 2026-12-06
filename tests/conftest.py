"""テスト全体で使うフィクスチャ。共有の定数と補助関数は helpers.py。"""

import os
import sys

import pytest
from helpers import pyc

from noct_launch.core import cli_unit
from noct_launch.core.manager import UnitManager
from noct_launch.custom import controller


@pytest.fixture(autouse=True)
def _short_stop_timeout(monkeypatch):
    """停止待ちの30秒を縮める。CTRL_BREAK が届かない・無視する子プロセスがあると、
    停止テストのたびに 30 秒待たされてテスト全体が極端に遅くなるのを防ぐ。
    """
    monkeypatch.setattr(cli_unit, "STOP_TIMEOUT", 0.5)


@pytest.fixture
def mgr(tmp_path):
    m = UnitManager(tmp_path)
    yield m
    m.stop_all()


@pytest.fixture
def env(tmp_path, monkeypatch):
    """フラグファイルの有無を「仮想環境が動いているか」に見立てたコマンド一式。"""
    monkeypatch.setattr(controller, "WAIT_POLL_INTERVAL", 0.1)
    flag = tmp_path / "up.flag"
    f = repr(str(flag))
    cmds = {
        "start": pyc(f"open({f},'w').close(); print('started')"),
        "stop": pyc(f"import os; os.remove({f}); print('stopped')"),
        "status": pyc(
            f"import os,sys; e=os.path.exists({f}); "
            "print('Up' if e else 'Off'); sys.exit(0 if e else 1)"
        ),
    }
    return flag, cmds


@pytest.fixture
def own_venv(monkeypatch, tmp_path):
    """`uv run` で起動したのと同じ状態を作り、(venv, Scripts, 無関係なパス) を返す。"""
    venv = tmp_path / "venv"
    scripts = venv / "Scripts"
    other = str(tmp_path / "other")
    monkeypatch.setattr(sys, "prefix", str(venv))
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "base"))
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    # 表記ゆれ(大文字・末尾の区切り)があっても取り除けること
    monkeypatch.setenv(
        "PATH", os.pathsep.join([str(scripts).upper() + "\\", other, str(scripts)])
    )
    return str(venv), str(scripts), other
