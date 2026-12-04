# noct-launch

Windows専用の常駐CLIプログラム用ランチャー。設定済みのコマンドを起動・停止・再起動し、プロセスツリーのCPU・メモリ・ログをブラウザUIで見られる。

# アプリケーション詳細

## コマンド

- 起動: `uv run noct-launch`(http://127.0.0.1:29831/ が開く。`--port N` でポート変更、`--no-browser` でブラウザを開かない)
- テスト: `uv run pytest -q`。実際にプロセスを起動するので Windows 上でしか動かない。
- Lint / 整形: `uv run ruff check .` と `uv run ruff format .`(dev 依存。`--fix` で自動修正)
- データ: `<repo>/data`(環境変数 `NOCT_LAUNCH_HOME` で変更)。ファイルの一覧は `docs/design.md`。
## 構成

- `src/noct_launch/manager.py`: 中核。項目の保存・読み込み(`programs.json`)、`runs.json` による再接続、CLI のプロセスの起動・停止と CPU・メモリの計測、種類(CLI / カスタム型)ごとの処理の振り分け。`RLock` でスレッドセーフにしてある。デーモンスレッド(`sampler_loop`)が実行中のプログラムを2秒ごとに計測する。
- `src/noct_launch/models.py`: 項目の定義(`Program` / `ProgramIn` / `Commands`)と ID の検証。
- `src/noct_launch/logs.py`: ログファイル(`logs/`)の置き場所・一覧・掃除・改名・末尾の読み出しと、表示用のデコード(UTF-8 / OEM コードページの混在、ANSI の除去)。
- `src/noct_launch/custom_controller.py`: カスタム型の操作(起動・停止・再起動をスレッドで実行)、状態の取得、統計のモニタ。`Manager.custom` から使う。`loop` が(既定で)5秒ごとに状態コマンドを実行する。
- `src/noct_launch/custom.py`: カスタム型の補助(コマンドの実行とタイムアウト、統計の解釈、実行時の状態 `CustomState`)。コマンドの取り決めと `programs.json` の形式は公開仕様として `docs/custom-commands.md` にまとめてあり、変えるときは同じコミットで更新する。
- `src/noct_launch/settings.py`: `settings.toml` の読み込みと雛形の生成(形式は公開仕様として `docs/settings.md`)。
- `src/noct_launch/procutil.py`: 子プロセスの補助(作業フォルダの既定値、ランチャーの venv を除いた環境変数、プロセスツリーの取得と強制終了)。
- `src/noct_launch/templates.py`: カスタム型のテンプレートの読み込み(既定 + 利用者のファイルを id 単位で合わせる)。`/api/templates` が編集画面を開くたびに呼ぶ。placeholder の置換と pattern の検証はブラウザ側(`index.html`)。
- `src/noct_launch/winproc.py`: ctypes による Windows のプロセス操作。再接続したプロセスを Popen と同じ形で扱う `AttachedProcess` と、別コンソールの子に CTRL_BREAK を送る補助プロセス(このファイル自体をスクリプトとして実行する)。
- `src/noct_launch/app.py`: FastAPI の薄い層と、Host / Origin をチェックするミドルウェア。
- `src/noct_launch/tray.py`: タスクトレイ常駐版(`noct-launch-tray`、gui-scripts なのでコンソールなしで起動する。`--port N` のみ)。uvicorn をスレッドで動かし、メインスレッドは pystray。ミューテックスで二重起動を防ぐ。
- `src/noct_launch/static/index.html`: UI のすべて。素の JS でビルド不要。`/api/programs` を2秒ごとにポーリングする。

## テストの書き方

- テストを追加するときは、テスト関数の docstring に、そのテストを追加した意図を日本語で書く。何を確認するかの言い換えではなく、何を守りたいのか(防ぎたい不具合・保ちたい仕様)が分かるように書く。
- テストの内容を変えたときは、docstring も合わせて直す。

## ドキュメント

- `docs/design.md`: 実装済み・決定した仕様とその理由(開発者向け)。方針を変えるときは先に更新する。
- `docs/roadmap.md`: 今後の予定と未解決の課題。
- 公開仕様(利用者・外部が依存するもの)は、変えるときに同じコミットで更新する。
  - `docs/custom-commands.md`: カスタム型のコマンドの取り決め、`programs.json` の形式、ID の書式
  - `docs/settings.md`: `settings.toml`
  - `docs/custom-templates.md`: `custom-templates.toml`(既定は `src/noct_launch/default_templates.toml`)
- 公開仕様の文書には、利用者に必要なことだけを書く。実現手段や内部の事情は `docs/design.md` かコードのコメントに書く。些末なワークアラウンドは、全体のドキュメントでなくコードのコメントに書く。

## 決定事項(相談なしに覆さない)

詳細と理由は `docs/design.md`。

- 意図的に範囲外: 異常終了時の自動再起動 / Windows ログオン時の自動起動。
- ランチャーを終了しても(強制終了でも)、管理下のプログラムは止めない。子は Job Object に入れず、PID と作成時刻を `runs.json` に保存して、次の起動時に作成時刻まで一致したものだけに再接続する。
- セキュリティ: `127.0.0.1` のみにバインドし、Host / Origin のチェックと起動ごとのトークン認証を外さない。任意のコマンドを実行できるアプリなので。
- `command` は1つの文字列のまま `Popen` に渡す(シェルは使わない)。

## はまりどころ

プロセス制御やコンソール周りの細かい事情は、該当コード(`manager.py` の `start` / `stop` / `_sample_one`、`tray.py`、`app.py` のミドルウェア、テスト)のコメントに書いてある。ここにはコードの外の注意だけを置く。

- `uv run` を `TerminateProcess` で終了しても、その子の Python は生き残る。テスト用スクリプトから `uv run` でサーバーを起動した場合は、`uv` の PID ではなく、ポートを listen している PID を kill すること。
