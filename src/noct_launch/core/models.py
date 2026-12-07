"""ユニット設定の型と、その検証。

units.json の形式と id の書式は内部仕様として docs/design.md に書いてある。
変えるときはドキュメントも直すこと(旧形式のユニットを読める方針も守る)。
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

# 一覧のグラフに出す CPU・メモリの点数(CLI・カスタム型で共通)
HISTORY_LEN = 60


class Commands(BaseModel):
    """カスタム型の各コマンド。取り決めは docs/custom-commands.md を参照。"""

    start: str = ""
    stop: str = ""
    restart: str = ""  # 空なら停止 → 起動
    status: str = ""
    metrics: str = ""
    terminal: str = ""
    log: str = ""

    @field_validator("*")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


# カスタム型のコマンドの名前(テンプレートの検証でも使う)
COMMAND_KEYS: tuple[str, ...] = tuple(Commands.model_fields)
# 改名したコマンドの名前(旧 → 新)。旧データの移行(core.migrate)と、
# テンプレートで旧名を見つけたときの警告(custom.templates)で使う
RENAMED_COMMAND_KEYS = {"stats": "metrics"}


# id の書式。ログのファイル名(<id>.<日時>.log)や URL にそのまま使うので、
# どの OS のファイル名でも問題にならない文字に限る。
#
# 小文字だけにするのは、Windows(と macOS の既定)では
# ファイル名の大文字小文字が区別されないので、
# 万が一大文字小文字違いのユニットがあると想定外の動作が起こり得るため。
# 先頭の "-" はコマンドのオプションと紛らわしいので禁止している。
ID_MAX_LEN = 32
_ID_RE = re.compile(rf"[a-z0-9_][a-z0-9_-]{{0,{ID_MAX_LEN - 1}}}")
# 使えない id。Windows の予約デバイス名(拡張子を付けてもファイル名にできない)と、
# API のパスと重なるもの(PUT /api/units/order は並べ替え)。
# Unix 系の予約名("." と "..")は文字種の限定により入力できない。
_RESERVED_IDS = frozenset(
    {"con", "prn", "aux", "nul", "order"}
    | {f"{d}{i}" for d in ("com", "lpt") for i in range(10)}
)


def check_id(v: str) -> str:
    """UI・API から指定された id を確かめる。使えなければ ValueError。"""
    if not _ID_RE.fullmatch(v):
        raise ValueError(
            f"ID は半角の小文字英数字と _ - で、{ID_MAX_LEN}文字までにしてください"
            "(先頭に - は使えません)"
        )
    if v in _RESERVED_IDS:
        raise ValueError(f"ID に「{v}」は使えません(予約されている名前です)")
    return v


# 実行中に id を変えようとしたときのエラー(CLI 型・カスタム型で共通)
RENAME_WHILE_RUNNING = (
    "実行中は ID を変更できません。停止してから、もう一度保存してください"
)


# グループ。ユニットの group にグループ名(画面に出す名前そのもの)を持たせる。グループ自体の
# 並び順と空のグループは groups.json(UnitManager)。名前は大文字小文字を区別する
DEFAULT_GROUP = (
    "Default"  # グループが未設定のユニットの受け皿。名前の変更・削除はできない
)
GROUP_MAX_LEN = 64
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def check_group(v: str) -> str:
    """UI・API から指定されたグループ名を確かめ、前後の空白を除いて返す。"""
    v = v.strip()
    if not v:
        raise ValueError("グループ名を入力してください")
    if len(v) > GROUP_MAX_LEN:
        raise ValueError(f"グループ名は{GROUP_MAX_LEN}文字までにしてください")
    if _CONTROL_RE.search(v):
        raise ValueError("グループ名に改行などの制御文字は使えません")
    return v


def coerce_group(v: object) -> str:
    """units.json の group を読む。無い・空・文字列でなければ DEFAULT_GROUP。

    手で編集されうるので、使えない値でも起動を止めない(order と同じ方針)。
    """
    if isinstance(v, str):
        try:
            return check_group(v)
        except ValueError:
            pass
    return DEFAULT_GROUP


class UnitBase(BaseModel):
    name: str = Field(min_length=1)
    # 所属するグループの名前。未設定のユニット(この仕組みを入れる前の形式を含む)は Default
    group: str = DEFAULT_GROUP
    # "cli": command を常駐プロセスとして起動する / "custom": commands の各コマンドで扱う
    # units.json に kind がないユニット(旧形式)は cli
    kind: Literal["cli", "custom"] = "cli"
    command: str = ""  # cli のときのみ
    commands: Commands | None = None  # custom のときのみ
    # 作業フォルダ(cli のときのみ)。空ならコマンドの親フォルダ(フルパスでなければ起動元)
    cwd: str = ""
    # UI から別タブで開くリンク先。空なら無し。javascript: 等を防ぐため http(s) のみ許可
    url: str = ""

    @field_validator("group", mode="before")
    @classmethod
    def _check_group(cls, v: object) -> str:
        return coerce_group(v)

    @field_validator("url")
    @classmethod
    def _check_url(cls, v: str) -> str:
        v = v.strip()
        if v and not re.match(r"https?://\S+$", v, re.IGNORECASE):
            raise ValueError("URL は http:// または https:// で始めてください")
        return v

    @model_validator(mode="after")
    def _check_kind(self) -> UnitBase:
        # 種類に関係しない側は捨てる(保存時に混ざらないように)
        if self.kind == "cli":
            self.command = self.command.strip()
            self.cwd = self.cwd.strip()
            self.commands = None
            if not self.command:
                raise ValueError("コマンドを入力してください")
        else:
            self.command = ""
            self.cwd = ""
            c = self.commands
            # コマンドはどれも任意(監視だけ・ターミナルを開くだけのユニットも作れる)。
            # 何も設定されていないユニットは、何もできないので保存させない
            if not (c and any(getattr(c, k) for k in COMMAND_KEYS)):
                raise ValueError("コマンドを1つ以上入力してください")
        return self

    def dump(self) -> dict:
        """units.json に書く形。種類に関係しないフィールドは出さない。"""
        d = self.model_dump()
        if self.kind == "cli":
            d.pop("commands")
        else:
            d.pop("command")
            d.pop("cwd")
        return d


class UnitIn(UnitBase):
    """UI・API からの登録・編集の内容。id は利用者が決める(必須)。"""

    id: str

    @field_validator("id")
    @classmethod
    def _check_id(cls, v: str) -> str:
        return check_id(v)

    # 親の(読み込み用の寛容な)検証を同名で置き換える。UI・API からの不正な名前は、
    # 黙って Default にせずエラーにする(省略時は既定値の Default。文字列でない値は
    # pydantic の型の検証で弾かれる)
    @field_validator("group")
    @classmethod
    def _check_group(cls, v: str) -> str:
        return check_group(v)


class Unit(UnitBase):
    # units.json から読むときは書式を確かめない(手で書かれた id もそのまま使う)
    id: str
    # 表示順(0 始まりの連番)。UnitIn には含めない(編集で順序が変わらないように)
    order: int = 0
