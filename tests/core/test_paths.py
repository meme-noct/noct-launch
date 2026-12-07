"""データフォルダの場所と .env(core/paths.py)のテスト"""

import os
from pathlib import Path

import platformdirs
import pytest
from helpers import write_text

from noct_launch.core import paths
from noct_launch.core.paths import HOME_ENV, HomeError, default_home, read_dotenv


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """リポジトリのルートに見立てたフォルダ(.env はまだない)。環境変数は消しておく。"""
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.setattr(paths, "REPO_ROOT", root)
    monkeypatch.delenv(HOME_ENV, raising=False)
    return root


def test_env_var_wins_over_dotenv(repo, tmp_path, monkeypatch):
    """環境変数が .env より優先されること(一時的に別のデータフォルダで起動できるように)。"""
    write_text(repo / ".env", f"{HOME_ENV}={tmp_path / 'from-dotenv'}\n")
    monkeypatch.setenv(HOME_ENV, str(tmp_path / "from-env"))
    assert default_home() == tmp_path / "from-env"


def test_repo_dotenv_sets_home(repo, tmp_path):
    """リポジトリのルートの .env で、データフォルダを指定できること。
    Windows のパスの \\ がエスケープとして解釈されない書き方で、書いたとおりのパスになること。
    """
    for line in (
        f"{HOME_ENV}={tmp_path / 'home'}",
        f"{HOME_ENV}='{tmp_path / 'home'}'",
    ):
        write_text(repo / ".env", line + "\n")
        assert default_home() == tmp_path / "home"


def test_relative_home_in_dotenv_is_relative_to_dotenv(repo):
    """.env の相対パスは、起動したフォルダではなく .env のあるフォルダを基準にすること
    (リポジトリごと移動しても、同じ .env で同じ相対位置のデータフォルダを使えるように)。
    """
    write_text(repo / ".env", f"{HOME_ENV}=./data\n")
    assert default_home() == repo / "data"


def test_without_dotenv_uses_user_data_dir(repo):
    """.env も環境変数もなければ、OS の標準のアプリデータの場所を使うこと。
    appauthor を省くと Windows では noct-launch\\noct-launch と二重になるので、それも防ぐ。
    """
    expected = platformdirs.user_data_dir("noct-launch", appauthor=False)
    assert default_home() == Path(expected)
    assert not expected.endswith(os.path.join("noct-launch", "noct-launch"))


def test_relative_home_in_env_var_is_error(repo, monkeypatch):
    """環境変数の相対パスはエラーにすること(起動したフォルダによって別のデータフォルダを
    使ってしまうのを防ぐ)。
    """
    monkeypatch.setenv(HOME_ENV, "data2")
    with pytest.raises(HomeError, match="絶対パス"):
        default_home()


def test_repo_dotenv_is_read_without_touching_environ(repo):
    """リポジトリのルートの .env を読み、値は os.environ に入れないこと
    (ユニットの子プロセスに機密情報を引き継がせない)。
    """
    write_text(repo / ".env", "NOCT_TEST_SECRET=s3cret\n")
    assert read_dotenv() == {"NOCT_TEST_SECRET": "s3cret"}
    assert "NOCT_TEST_SECRET" not in os.environ
