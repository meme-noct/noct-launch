"""カスタム型のテンプレート(custom/templates.py、custom-templates.toml)のテスト。"""

import logging
import re
import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from noct_launch.app import TOKEN, app
from noct_launch.core.manager import UnitManager
from noct_launch.core.paths import DataPaths
from noct_launch.custom.templates import USE_RE, ensure_user_file, load_templates

MINIMAL = """
[[template]]
id = "mine"
label = "自作"
  [[template.placeholder]]
  name = "x"
  label = "値"
  [template.commands]
  start = 'run {{x}}'
"""


DEFAULT_IDS = ["docker-desktop", "docker-on-any-wsl", "hyperv"]


def _by_id(templates):
    return {t["id"]: t for t in templates}


def test_default_templates_are_valid():
    """同梱の既定テンプレートが警告なしで読め、同梱の3つ(docker-desktop・docker-on-any-wsl・hyperv)が、この順で揃っていること。
    既定ファイルを壊したまま出荷し、UI のテンプレートが空になる事故を防ぐ。
    """
    templates, warnings = load_templates(Path("does-not-exist.toml"))
    assert warnings == []
    assert list(_by_id(templates)) == DEFAULT_IDS


def test_default_placeholders_match_commands():
    """既定テンプレートで、宣言した placeholder がどれかのコマンドで使われ、
    コマンドで使う {{名前}} がすべて宣言されていること(入力させたのに効かない、
    入力欄がないので置換されない、という食い違いを防ぐ)。
    """
    for t in load_templates(Path("none.toml"))[0]:
        used = {n for c in t["commands"].values() for n in USE_RE.findall(c)}
        assert used == {p["name"] for p in t["placeholders"]}, t["id"]


def test_docker_keeps_go_template_braces():
    """docker の {{.State.Status}} のような他の記法は placeholder として扱われず、
    そのまま残ること(宣言していないので警告も出ない)。
    """
    docker = _by_id(load_templates(Path("none.toml"))[0])["docker-on-any-wsl"]
    assert "{{.State.Status}}" in docker["commands"]["status"]
    assert not USE_RE.search("{{.State.Status}}")


def test_docker_desktop_runs_without_wsl_or_sh():
    """docker-desktop テンプレートが wsl も sh も使わないこと。Windows 側の docker.exe
    を直接呼ぶ前提のテンプレートに、WSL 用のコマンドが紛れ込んで動かなくなる事故を防ぐ。
    入力欄はコンテナ名だけ(ディストロ名は不要)。
    """
    t = _by_id(load_templates(Path("none.toml"))[0])["docker-desktop"]
    assert [p["name"] for p in t["placeholders"]] == ["container"]
    for key, cmd in t["commands"].items():
        assert "wsl" not in cmd.replace("{{container}}", ""), key
        assert " sh -c" not in cmd, key
    assert "{{.State.Status}}" in t["commands"]["status"]


def test_default_patterns_work_as_regex():
    """既定の pattern が(ブラウザの JS と同じ意味で)狙いどおり通す・弾くこと。
    移行前に JS に直書きしていた検証を、設定ファイルに移して緩めていないことの確認。
    """
    hv = _by_id(load_templates(Path("none.toml"))[0])["hyperv"]
    pats = {p["name"]: re.compile(p["pattern"]) for p in hv["placeholders"]}
    assert pats["ps1"].search(r"C:\Program Files\vm\start.ps1")
    assert not pats["ps1"].search(r"C:\vm\a$b.ps1")
    assert not pats["ps1"].search(r"vm\start.ps1")
    assert pats["vm"].search("dev vm 日本語")
    assert not pats["vm"].search("dev  vm")  # 連続した空白
    assert not pats["vm"].search("a'b") and not pats["vm"].search('a"b')
    assert not pats["vm"].search("a\\b")
    assert pats["host"].search("user@dev-vm.local")
    assert not pats["host"].search("user@host; calc")


def test_user_file_overrides_and_adds(tmp_path):
    """同じ id は利用者のもので丸ごと置き換わり(順序は既定のまま)、新しい id は
    末尾に足されること。既定を一部だけ直したい、自作を足したい、の両方に応えるため。
    """
    f = tmp_path / "c.toml"
    f.write_text(
        MINIMAL
        + """
[[template]]
id = "docker-on-any-wsl"
label = "上書き"
  [template.commands]
  start = 'mine'
""",
        encoding="utf-8",
    )
    templates, warnings = load_templates(f)
    assert warnings == []
    assert [t["id"] for t in templates] == [*DEFAULT_IDS, "mine"]
    docker = _by_id(templates)["docker-on-any-wsl"]
    assert docker["label"] == "上書き" and docker["placeholders"] == []
    assert docker["commands"]["start"] == "mine" and docker["commands"]["stop"] == ""


def test_user_file_with_bom_is_read(tmp_path):
    """BOM 付きの UTF-8 で保存された利用者のファイルも読めること。
    BOM を付けるエディタで編集しただけで、自作のテンプレートが丸ごと無視されるのを防ぐ。
    """
    f = tmp_path / "c.toml"
    f.write_text(MINIMAL, encoding="utf-8-sig")
    templates, warnings = load_templates(f)
    assert warnings == []
    assert _by_id(templates)["mine"]["label"] == "自作"


def test_broken_user_file_keeps_defaults(tmp_path, caplog):
    """利用者のファイルが TOML として壊れていても、既定は使え、警告が出ること。
    手書きのファイルの typo でテンプレート機能全体が使えなくなるのを防ぐ。
    """
    f = tmp_path / "c.toml"
    f.write_text("[[template\nid=", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        templates, warnings = load_templates(f)
    assert [t["id"] for t in templates] == DEFAULT_IDS
    assert len(warnings) == 1 and "c.toml" in warnings[0]
    assert "c.toml" in caplog.text


def test_placeholder_required_flag(tmp_path):
    """placeholder は既定で必須(required = true)で、required = false にすると任意に
    なること。真偽値でない値は警告して必須として扱い、空を通してコマンドが壊れる側に倒れない。
    """
    f = tmp_path / "c.toml"
    f.write_text(
        """
[[template]]
id = "r"
  [[template.placeholder]]
  name = "a"
  [[template.placeholder]]
  name = "b"
  required = false
  [[template.placeholder]]
  name = "c"
  required = "no"
  [template.commands]
  start = 'x {{a}} {{b}} {{c}}'
""",
        encoding="utf-8",
    )
    templates, warnings = load_templates(f)
    phs = {p["name"]: p["required"] for p in _by_id(templates)["r"]["placeholders"]}
    assert phs == {"a": True, "b": False, "c": True}
    assert len(warnings) == 1 and "required" in warnings[0]


def test_invalid_entries_are_skipped_with_warnings(tmp_path):
    """不正な1件だけを警告つきで無視し、ほかは有効なままであること。
    宣言のない {{名前}}(打ち間違い)にも気づけること。
    """
    f = tmp_path / "c.toml"
    f.write_text(
        MINIMAL
        + """
[[template]]
label = "id なし"
  [template.commands]
  start = 'a'

[[template]]
id = "empty"
  [template.commands]
  start = ' '

[[template]]
id = "typo"
  [[template.placeholder]]
  name = "bad name"
  [[template.placeholder]]
  name = "a"
  [template.commands]
  start = 'x {{a}} {{b}}'
  bogus = 'y'
""",
        encoding="utf-8",
    )
    templates, warnings = load_templates(f)
    ids = [t["id"] for t in templates]
    assert ids == [*DEFAULT_IDS, "mine", "typo"]
    joined = "\n".join(warnings)
    assert "id がない" in joined and "empty" in joined
    assert "bad name" in joined and "{{b}}" in joined and "bogus" in joined
    assert [p["name"] for p in _by_id(templates)["typo"]["placeholders"]] == ["a"]


def test_renamed_command_key_warns_with_new_name(tmp_path):
    """改名前のキー(stats)を使い続けている利用者のファイルで、ただ「未知のコマンド」と
    出すのではなく、新しいキー名(metrics)を案内すること。読み替えはしない
    (利用者が書くファイルなので、本人に直してもらう)。
    """
    f = tmp_path / "c.toml"
    f.write_text(
        MINIMAL.replace("start = 'run {{x}}'", "start = 'run {{x}}'\n  stats = 's'"),
        encoding="utf-8",
    )
    templates, warnings = load_templates(f)
    assert len(warnings) == 1 and "metrics" in warnings[0] and "未知" not in warnings[0]
    assert _by_id(templates)["mine"]["commands"]["metrics"] == ""


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NOCT_LAUNCH_HOME", str(tmp_path))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        assert c.get(f"/?token={TOKEN}").status_code == 200
        yield c


def test_api_templates_rereads_file_each_time(client, tmp_path):
    """編集画面を開くたびにファイルを読み直し、再起動なしで変更が反映されること
    (テンプレートを試行錯誤しながら書けるように)。
    """
    r = client.get("/api/templates").json()
    assert [t["id"] for t in r["templates"]] == DEFAULT_IDS
    DataPaths(tmp_path).templates_file.write_text(MINIMAL, encoding="utf-8")
    r = client.get("/api/templates").json()
    assert [t["id"] for t in r["templates"]] == [*DEFAULT_IDS, "mine"]
    assert r["warnings"] == []


def test_user_file_is_generated_commented_out(tmp_path):
    """custom-templates.toml がなければ、既定をコメントアウトしたコピーを作ること。
    コメントのままなら何も上書きせず(既定の更新に追従できる)、# を外せばそのまま
    有効なテンプレートとして読めること。既存のファイルには触れないこと。
    """
    f = tmp_path / "custom-templates.toml"
    ensure_user_file(f)
    assert tomllib.loads(f.read_text(encoding="utf-8")) == {}
    defaults = load_templates(Path("none.toml"))[0]
    assert load_templates(f) == (defaults, [])

    # 行頭の "# "(空行は "#")を外すと、既定と同じ内容が読める
    lines = f.read_text(encoding="utf-8").splitlines()
    body = [
        ln.removeprefix("# ").removeprefix("#") for ln in lines if ln.startswith("#")
    ]
    start = body.index("[[template]]")
    f.write_text("\n".join(body[start:]) + "\n", encoding="utf-8")
    assert load_templates(f) == (defaults, [])

    f.write_text("", encoding="utf-8")
    ensure_user_file(f)
    assert f.read_text(encoding="utf-8") == ""


def test_manager_creates_templates_file(tmp_path):
    """UnitManager の起動でデータフォルダに custom-templates.toml が作られること。"""

    UnitManager(tmp_path)
    assert DataPaths(tmp_path).templates_file.exists()
