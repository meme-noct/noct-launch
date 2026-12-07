"""データフォルダの場所と .env(core/paths.py)のテスト"""

import os
from pathlib import Path

import platformdirs
import pytest
from helpers import write_text

from noct_launch.core import paths
from noct_launch.core.manager import UnitManager
from noct_launch.core.paths import (
    HOME_ENV,
    DataPaths,
    HomeError,
    default_home,
    read_dotenv,
)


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


def test_repo_dotenv_without_home_uses_repo_data(repo):
    """.env があっても NOCT_LAUNCH_HOME を書いていなければ、リポジトリの data/ を使うこと
    (リポジトリから動かしている利用者が、空の .env を置くだけで従来どおり使える)。
    """
    write_text(repo / ".env", "# empty\n")
    assert default_home() == repo / "data"


def test_without_dotenv_uses_user_data_dir(repo):
    """.env も環境変数もなければ、OS の標準のアプリデータの場所を使うこと。
    appauthor を省くと Windows では noct-launch\\noct-launch と二重になるので、それも防ぐ。
    """
    expected = platformdirs.user_data_dir("noct-launch", appauthor=False)
    assert default_home() == Path(expected)
    assert not expected.endswith(os.path.join("noct-launch", "noct-launch"))


def test_relative_home_in_dotenv_is_error(repo):
    """.env の相対パスは、基準のフォルダで迷わないようエラーにすること
    (起動したフォルダによって別のデータフォルダを使ってしまうのを防ぐ)。
    """
    write_text(repo / ".env", f"{HOME_ENV}=data2\n")
    with pytest.raises(HomeError, match="絶対パス"):
        default_home()


def test_relative_home_in_env_var_is_error(repo, monkeypatch):
    """環境変数の相対パスもエラーにすること(起動したフォルダによって別のデータフォルダを
    使ってしまうのを防ぐ。.env と扱いを揃える)。
    """
    monkeypatch.setenv(HOME_ENV, "data2")
    with pytest.raises(HomeError, match="絶対パス"):
        default_home()


def test_config_dotenv_is_read_when_repo_has_none(repo, tmp_path):
    """リポジトリのルートに .env がなければ、データフォルダの config/.env を読むこと。
    値は os.environ に入れない(ユニットの子プロセスに機密情報を引き継がせない)。
    """
    p = DataPaths(tmp_path / "home")
    write_text(p.dotenv_file, "NOCT_TEST_SECRET=s3cret\n")
    assert read_dotenv(p) == {"NOCT_TEST_SECRET": "s3cret"}
    assert "NOCT_TEST_SECRET" not in os.environ


def test_repo_dotenv_wins_over_config_dotenv(repo, tmp_path):
    """リポジトリのルートに .env があれば、config/.env は読まないこと(両方を混ぜない)。"""
    p = DataPaths(tmp_path / "home")
    write_text(p.dotenv_file, "A=config\n")
    write_text(repo / ".env", "A=repo\n")
    assert read_dotenv(p) == {"A": "repo"}


def test_home_in_config_dotenv_is_error(repo, tmp_path):
    """config/.env の NOCT_LAUNCH_HOME は効かない(その .env の場所自体がデータフォルダで
    決まる)ので、効いたつもりにさせないよう、起動を止めること。
    """
    home = tmp_path / "home"
    write_text(DataPaths(home).dotenv_file, f"{HOME_ENV}={tmp_path / 'other'}\n")
    with pytest.raises(HomeError, match="config"):
        UnitManager(home)
