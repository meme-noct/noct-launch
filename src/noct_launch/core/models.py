"""項目(プログラム)の定義と、その検証。

programs.json の形式と id の書式は公開仕様として docs/custom-commands.md に
書いてある。変えるときはドキュメントも直すこと。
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
    stats: str = ""
    terminal: str = ""
    log: str = ""

    @field_validator("*")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


# カスタム型のコマンドの名前(テンプレートの検証でも使う)
COMMAND_KEYS: tuple[str, ...] = tuple(Commands.model_fields)


# id の書式。ログのファイル名(logs/<id>.<日時>.log)や URL にそのまま使うので、
# どの OS のファイル名でも問題にならない文字に限る。小文字だけにするのは、Windows
# (と macOS の既定)のファイル名が大文字小文字を区別せず、ログが混ざるのを防ぐため
ID_MAX_LEN = 32
_ID_RE = re.compile(rf"[a-z0-9_][a-z0-9_-]{{0,{ID_MAX_LEN - 1}}}")
# 使えない id。Windows の予約デバイス名(拡張子を付けてもファイル名にできない)と、
# API のパスと重なるもの(PUT /api/programs/order は並べ替え)。
# Unix 系の予約名("." と "..")は文字種で弾ける。先頭の "-" はコマンドの
# オプションと紛らわしいので書式で禁止している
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


class ProgramBase(BaseModel):
    name: str = Field(min_length=1)
    # "cli": command を常駐プロセスとして起動する / "custom": commands の各コマンドで扱う
    # programs.json に kind がない項目(旧形式)は cli
    kind: Literal["cli", "custom"] = "cli"
    command: str = ""  # cli のときのみ
    commands: Commands | None = None  # custom のときのみ
    # 作業フォルダ(cli のときのみ)。空ならコマンドの親フォルダ(フルパスでなければ起動元)
    cwd: str = ""
    # UI から別タブで開くリンク先。空なら無し。javascript: 等を防ぐため http(s) のみ許可
    url: str = ""

    @field_validator("url")
    @classmethod
    def _check_url(cls, v: str) -> str:
        v = v.strip()
        if v and not re.match(r"https?://\S+$", v, re.IGNORECASE):
            raise ValueError("URL は http:// または https:// で始めてください")
        return v

    @model_validator(mode="after")
    def _check_kind(self) -> ProgramBase:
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
            # コマンドはどれも任意(監視だけ・ターミナルを開くだけの項目も作れる)。
            # 何も設定されていない項目は、何もできないので保存させない
            if not (c and any(getattr(c, k) for k in COMMAND_KEYS)):
                raise ValueError("コマンドを1つ以上入力してください")
        return self

    def dump(self) -> dict:
        """programs.json に書く形。種類に関係しない項目は出さない。"""
        d = self.model_dump()
        if self.kind == "cli":
            d.pop("commands")
        else:
            d.pop("command")
            d.pop("cwd")
        return d


class ProgramIn(ProgramBase):
    """UI・API からの登録・編集の内容。id は利用者が決める(必須)。"""

    id: str

    @field_validator("id")
    @classmethod
    def _check_id(cls, v: str) -> str:
        return check_id(v)


class Program(ProgramBase):
    # programs.json から読むときは書式を確かめない(手で書かれた id もそのまま使う)
    id: str
    # 表示順(0 始まりの連番)。ProgramIn には含めない(編集で順序が変わらないように)
    order: int = 0
