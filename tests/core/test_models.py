"""ユニット設定の型(core/models.py)のテスト: id の書式、必須のコマンド、units.json の形式。"""

import json

import pytest
from helpers import SLEEPER, custom_unit, unit, write_text
from pydantic import ValidationError

from noct_launch.core.manager import UnitManager
from noct_launch.core.models import Commands, UnitIn
from noct_launch.core.paths import DataPaths


@pytest.mark.parametrize(
    "good", ["a", "web_api-2", "_x", "0", "a" * 32, "con1", "com10"]
)
def test_valid_ids(good):
    """ログのファイル名として問題のない id は、通常どおり登録できること。"""
    assert unit(SLEEPER, id=good).id == good


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "Api",  # 大文字(Windows ではファイル名の大文字小文字が区別されず、ログが混ざる)
        "a.b",
        "a/b",
        "a b",
        "あ",
        "-a",  # コマンドのオプションと紛らわしい
        "a" * 33,
        # Windows の予約デバイス名(拡張子を付けてもファイル名にできない)
        "con",
        "nul",
        "prn",
        "aux",
        "com1",
        "lpt9",
        "com0",
        # PUT /api/units/order(並べ替え)と重なり、編集できなくなる
        "order",
    ],
)
def test_invalid_ids_rejected(bad):
    """ログのファイル名や API のパスにしたときに壊れる id を、登録時に弾くこと。"""
    with pytest.raises(ValidationError):
        unit(SLEEPER, id=bad)


@pytest.mark.parametrize(
    "body",
    [
        {"name": "a", "command": "  "},
        {"name": "a", "kind": "custom"},
        {"name": "a", "kind": "custom", "commands": {}},
        {"name": "a", "kind": "custom", "commands": {"start": "  ", "log": ""}},
        {"name": "a", "kind": "vm", "command": "x"},
    ],
)
def test_required_commands(body):
    """CLI のコマンド、またはカスタム型のコマンド(どれか1つ)が何もないユニット設定を、
    何もできないユニットとして保存させないこと。
    """
    with pytest.raises(ValidationError):
        UnitIn(id="a", **body)  # id があっても、コマンドがないことで弾かれる


def test_any_single_command_is_enough(mgr):
    """監視だけ・ssh を開くだけのユニットのように、コマンドが1つだけのユニットも登録できること。"""
    for key in ("start", "metrics", "terminal", "status", "log"):
        assert mgr.create(
            UnitIn(id=key, name=key, kind="custom", commands=Commands(**{key: "x"}))
        ).commands


def test_group_defaults_and_is_trimmed():
    """グループを指定しないユニットは Default に入り、前後の空白は除いて保存すること。
    空白の有無だけが違う名前のグループが別々にできるのを防ぐ。
    """
    assert unit(SLEEPER).group == "Default"
    assert unit(SLEEPER, group="  開発 ").group == "開発"


@pytest.mark.parametrize("bad", ["", "   ", "a\nb", "a\tb", "x" * 65, None, 1])
def test_invalid_group_rejected(bad):
    """UI・API から届いた使えないグループ名(空・制御文字・長すぎる・文字列でない)を、
    黙って Default に入れずにエラーにすること(利用者が気づかないまま別のグループに入らない)。
    """
    with pytest.raises(ValidationError):
        unit(SLEEPER, group=bad)


def test_cwd_kept_only_for_cli(tmp_path):
    """cwd は CLI 型だけが持ち、カスタム型の units.json には混ざらないこと。"""
    cli = UnitIn(id="a", name="a", command="x.exe", cwd=" C:\\w ")
    assert cli.cwd == "C:\\w" and cli.dump()["cwd"] == "C:\\w"
    custom = UnitIn(
        id="b", name="b", kind="custom", cwd="C:\\w", commands={"start": "x"}
    )
    assert "cwd" not in custom.dump()


def test_units_json_format(tmp_path, env):
    """kind のない旧形式は CLI として読め、保存時には種類に関係しないフィールドを書かないこと
    (docs/custom-commands.md の units.json の形式)。
    """
    write_text(
        DataPaths(tmp_path).units_file,
        json.dumps([{"id": "old", "name": "old", "command": "x"}]),
        encoding="utf-8",
    )
    m = UnitManager(tmp_path)
    assert m.get("old").kind == "cli"
    m.create(custom_unit(env[1]))
    saved = json.loads(DataPaths(tmp_path).units_file.read_text(encoding="utf-8"))
    assert saved[0]["kind"] == "cli" and "commands" not in saved[0]
    assert saved[1]["kind"] == "custom" and "command" not in saved[1]
    assert saved[1]["commands"]["status"] == env[1]["status"]
    assert [p.kind for p in UnitManager(tmp_path).list()] == ["cli", "custom"]
