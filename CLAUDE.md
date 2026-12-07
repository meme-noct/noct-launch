# noct-launch

Windows 専用のランチャー。常駐 CLI プログラムや仮想環境(VM・コンテナ)をユニットとして登録して、起動・停止・再起動し、状態・メトリクス・ログをブラウザ UI で見られる。

## 用語

文書・コード・UI では次の言葉を使う。詳細は `docs/glossary.md`。

| 書く言葉 | 意味 | 書かない言葉 |
|---|---|---|
| ユニット(`unit`) | 登録された管理対象(`units.json` の1要素) | 項目、プログラム、プログラム定義、エントリ、コマンド |
| CLI 型 / カスタム型(`kind`) | ユニットの種類 | コマンド型 |
| コマンド | 一般的な意味のコマンド。ユニット設定ではコマンド文字列(CLI 型の `command`、カスタム型の各コマンド) | (ユニット全体の意味では使わない) |
| 起動・停止コマンド | カスタム型の start / stop / restart(分けなければ再起動を含む) | 操作コマンド |
| プロセス / PID | OS 上で動いているもの / その ID | プログラム、(ユニットの ID を pid と書くこと) |
| メトリクス | CPU・メモリの使用量 | 統計 |
| 実行情報(`runs.json`) | 実行中の CLI 型ユニットの今の情報 | 実行の記録 |
| ユニットログ / 操作ログ / 拒否ログ | ユニットごとのログ / `operations.log` / `denied.log` | (どれかを指して単に)ログ、操作の記録 |
| ユニット設定 / ランチャー設定 | ユニットの設定 / `settings.toml`(区別が要るときだけ書き分ける) | 定義、アプリ設定 |
| フィールド | JSON・フォームの要素 | 項目 |
| 単位 | 数量の単位(コードでは `unit` を使わない) | ユニット |

## 決定事項(相談なしに覆さない)

詳細と理由は `docs/design.md`。

- 意図的に範囲外: 異常終了時の自動再起動 / Windows ログオン時の自動起動。
- ランチャーを終了しても(強制終了でも)、管理下のユニットは止めない。子は Job Object に入れず、PID と作成時刻を `runs.json` に保存して、次の起動時に作成時刻まで一致したものだけに再接続する。
- セキュリティ: `127.0.0.1` のみにバインドし、Host / Origin のチェックと起動ごとのトークン認証を外さない。任意のコマンドを実行できるアプリなので。
- `command` は1つの文字列のまま `Popen` に渡す(シェルは使わない)。

## ドキュメント

- `docs/design.md`: 実装済み・決定した仕様とその理由(開発者向け)。方針を変えるときは先に更新する。
- `docs/roadmap.md`: 今後の予定と未解決の課題。
- `docs/glossary.md`: 用語(文書・コード・UI で共通)。新しい概念に名前を付けるときは先に追加する。
- 公開仕様(利用者・外部が依存するもの)は、変えるときに同じコミットで更新する。
  - `README.md`: 初めてこのツールに触れた人に有用な情報を簡潔にまとめる
  - `docs/custom-commands.md`: カスタム型のコマンドの取り決め、既定テンプレートを使うための前提
  - `docs/custom-templates.md`: `custom-templates.toml`(既定は `src/noct_launch/custom/default_templates.toml`)
- 公開仕様の文書には、利用者に必要なことだけを書く。実現手段や内部の事情は `docs/design.md` かコードのコメントに書く。些末なワークアラウンドは、全体のドキュメントでなくコードのコメントに書く。

## コマンド

- 起動: `uv run noct-launch`(http://127.0.0.1:29831/ が開く。`--port N` でポート変更、`--no-browser` でブラウザを開かない)
- テスト: `uv run pytest -q`。実際にプロセスを起動するので Windows 上でしか動かない。
- JS のテスト: `npm test`(Node 22 以上。npm の依存はないので `npm install` は不要)。pytest とは別に実行する。
- Lint / 整形: `uv run ruff check .` と `uv run ruff format .`(dev 依存。`--fix` で自動修正)

## 構成

`src/noct_launch/` 直下は入口と Web 層だけにして、残りは役割ごとのサブパッケージ(`core/` / `custom/` / `win/`)に置く。依存の向きは `win` ← `core` ⇄ `custom`(`win` はどちらにも依存しない)。core のうち custom に依存してよいのは `manager.py` だけ(それ以外の core のファイルは custom を import しない。モジュール単位の循環を防ぐため)。

- 直下
  - `app.py`: FastAPI の薄い層と、Host / Origin をチェックするミドルウェア。
  - `__main__.py`: コンソール版の入口(`noct-launch`)。uvicorn には `"noct_launch.app:app"` を文字列で渡している。
  - `tray.py`: タスクトレイ常駐版(`noct-launch-tray`、gui-scripts なのでコンソールなしで起動する。`--port N` のみ)。uvicorn をスレッドで動かし、メインスレッドは pystray。ミューテックスで二重起動を防ぐ。
  - `opener.py`: サーバーの起動を待ってブラウザを開く(2つの入口で共用)。
  - `static/`: UI。素の JS の ES modules で、ビルド不要(`app.py` が `/static/*.js` として配る)。
    - `index.html`: マークアップと CSS。
    - `main.js`: DOM の配線と描画。`/api/units` を2秒ごとにポーリングする。一覧は morphdom で差分だけを反映する(`innerHTML` 全部まるごと作り直さない)。
    - `ui.js`: DOM に触らないロジック(ボタンの可否、カードの HTML、テンプレートの展開など)。テストはここに寄せる。
    - `morphdom.js`: 同梱した外部ライブラリ(MIT)。編集禁止、アップデート時はファイルごと差し替える
- `core/`
  - `manager.py`: 中核。ユニット設定とグループの保存・読み込み(`units.json` / `groups.json`)と、種類(CLI / カスタム型)別の特化モジュール(`UnitManager.cli_unit` / `UnitManager.custom_unit`)への振り分け。それぞれの担当クラスは共通する名前のメソッド(`start` / `stop` / `restart` / `status` / `read_log` / `open_terminal` / `forget` / `rename` など)を持つ。`RLock` でスレッドセーフにしてある。デーモンスレッド(`sampler_loop`)が2秒ごとに CLI 型ユニットを計測させる。
  - `cli_unit.py`: CLI 型。プロセスの起動・停止、CPU・メモリの計測、前回の起動から動き続けているプロセスへの再接続、作業フォルダ・ターミナルを開く処理。
  - `runs.py`: 実行情報(`runs.json`)の読み書きと、保存したプロセスが本人か(作成時刻が一致するか)の照合。プロセスの制御はしない。
  - `models.py`: ユニット設定の型(`Unit` / `UnitIn` / `Commands`)と ID の検証。
  - `logs.py`: ユニットログ(`log/units/`)の置き場所・一覧・掃除・改名・末尾の読み出し、見出し行(`=====`)の書き込みと、表示用のデコード(UTF-8 / OEM コードページの混在、ANSI の除去)。
  - `settings.py`: `settings.toml` の読み込みと雛形の生成。
  - `audit.py`: 操作ログ(`operations.log`)と拒否ログ(`denied.log`)。どちらもローテーションあり。`app.py` から使う。
  - `migrate.py`: 旧形式のデータの移行(旧構成 → `config/`・`log/`、`programs.json` → `units.json`、`stats` → `metrics`)。互換のための処理はここに集める。
  - `paths.py`: データフォルダの場所(`default_home`)と、その中のファイルの配置(`DataPaths`)、`.env` の読み込み(`os.environ` には入れない)。データフォルダ内のパスはここ以外で組み立てない。
  - `files.py`: データフォルダ以下の設定ファイルの読み書きの定型(BOM 付きの読み込み、雛形の作成、JSON の安全な保存)。
- `custom/`: カスタム型。コマンドの取り決めは公開仕様として `docs/custom-commands.md` にまとめてあり、変えるときは同じコミットで更新する。
  - `controller.py`: 操作(起動・停止・再起動をスレッドで実行)、状態の取得、メトリクスのモニタ。`UnitManager.custom_unit` から使う。`loop` が(既定で)5秒ごとに状態コマンドを実行する。
  - `commands.py`: コマンドの実行とタイムアウト、メトリクスの解釈、実行時の状態 `CustomState`。
  - `templates.py`: テンプレートの読み込み(既定の `default_templates.toml` + 利用者のファイルを id 単位で合わせる)。`/api/templates` が編集画面を開くたびに呼ぶ。placeholder の置換と pattern の検証はブラウザ側(`index.html`)。
- `win/`
  - `winproc.py`: ctypes による Windows のプロセス操作。再接続したプロセスを Popen と同じ形で扱う `AttachedProcess` と、別コンソールの子に CTRL_BREAK を送る補助プロセス(このファイル自体をスクリプトとして実行するので、標準ライブラリ以外を import しない)。
  - `procutil.py`: 子プロセスの補助(設定されたコマンドの起動 `popen_command`、作業フォルダの既定値、ランチャーの venv を除いた環境変数、プロセスツリーの取得と強制終了)。コマンドを起動するときは `popen_command` を通す。
  - `foreground.py`: 開いたエクスプローラー・ターミナルのウィンドウを前面に出す。

## テストの書き方

- テストは、主に守っている仕様を持つモジュールと同じ階層に置く(`src/noct_launch/core/manager.py` → `tests/core/test_manager.py`)。UnitManager 経由で動かす結合テストも、確かめたい仕様の持ち主の側に置く(例: CLI 型の操作は `tests/core/test_cli_unit.py`、カスタム型の操作は `tests/custom/test_controller.py`)。
- 共有の定数と補助関数は `tests/helpers.py`(`from helpers import ...`)、フィクスチャは `tests/conftest.py` に置く。`conftest` から直接 import しない。
- テストのファイル名は、フォルダが違っても重複させない(`tests/` 以下に `__init__.py` を置いていないため)。

- JS のテストも同じ階層に置く(`src/noct_launch/static/ui.js` → `tests/static/ui.test.js`)。`node:test` と `node:assert` だけを使う。DOM が要るロジックは、テストを書く前に `ui.js` 側へ純粋な関数として切り出す。

- テストを追加するときは、テスト関数の docstring(JS ではテストの先頭のコメント)に、そのテストを追加した意図を日本語で書く。何を確認するかの言い換えではなく、何を守りたいのか(防ぎたい不具合・保ちたい仕様)が分かるように書く。
- テストの内容を変えたときは、docstring も合わせて直す。

## はまりどころ

プロセス制御やコンソール周りの細かい事情は、該当コード(`core/cli_unit.py` の `start` / `_spawn` / `stop` / `sample`、`tray.py`、`app.py` のミドルウェア、テスト)のコメントに書いてある。ここにはコードの外の注意だけを置く。

- `uv run` を `TerminateProcess` で終了しても、その子の Python は生き残る。テスト用スクリプトから `uv run` でサーバーを起動した場合は、`uv` の PID ではなく、ポートを listen している PID を kill すること。
