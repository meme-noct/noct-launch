# noct-launch

Windows専用の常駐CLIプログラム用ランチャー。設定済みのコマンドを起動・停止・再起動し、プロセスツリーのCPU・メモリ・ログをブラウザUIで見られる。

# アプリケーション詳細

## コマンド

- 起動: `uv run noct-launch`(http://127.0.0.1:29831/ が開く。`--port N` でポート変更、`--no-browser` でブラウザを開かない)
- テスト: `uv run pytest -q`。実際にプロセスを起動するので Windows 上でしか動かない。
- Lint / 整形: `uv run ruff check .` と `uv run ruff format .`(dev 依存。`--fix` で自動修正)
- データ: `<repo>/data`。環境変数 `NOCT_LAUNCH_HOME` で変更できる。
  - `programs.json`: プログラム定義
  - `runs.json`: 再接続用の実行記録
  - `logs/<id>.YYYY-MM-DD_HHMMSS.log`: ログは起動ごとに分け、最終更新から14日で削除
  - `settings.toml`: 設定。なければ起動時に雛形を自動生成。形式は公開仕様として `docs/settings.md`。変えるときは同じコミットで更新する
  - `custom-templates.toml`: テンプレート定義。なければ既定をコメントアウトしたコピーを起動時に自動生成。形式は公開仕様として `docs/custom-templates.md`。既定は `src/noct_launch/default_templates.toml`。

## 構成

- `src/noct_launch/manager.py`: 中核。プログラム定義の保存・読み込み、プロセスの起動・停止、CPU・メモリの計測、ログ末尾の読み出し。`RLock` でスレッドセーフにしてある。デーモンスレッド(`sampler_loop`)が実行中のプログラムを2秒ごとに計測する。
- `src/noct_launch/custom.py`: カスタム型の項目の補助(コマンドの実行とタイムアウト、統計の解釈、実行時の状態、`settings.toml` の読み込み)。Manager 側の `custom_loop` が(既定で)5秒ごとに状態コマンドを実行する。コマンドの取り決めと `programs.json` の形式は公開仕様として `docs/custom-commands.md` にまとめてあり、変えるときは同じコミットで更新する。
- `src/noct_launch/templates.py`: カスタム型のテンプレートの読み込み(既定 + 利用者のファイルを id 単位で合わせる)。`/api/templates` が編集画面を開くたびに呼ぶ。placeholder の置換と pattern の検証はブラウザ側(`index.html`)。
- `src/noct_launch/winproc.py`: ctypes による Windows のプロセス操作。再接続したプロセスを Popen と同じ形で扱う `AttachedProcess` と、別コンソールの子に CTRL_BREAK を送る補助プロセス(このファイル自体をスクリプトとして実行する)。
- `src/noct_launch/app.py`: FastAPI の薄い層と、Host / Origin をチェックするミドルウェア。
- `src/noct_launch/tray.py`: タスクトレイ常駐版(`noct-launch-tray`、gui-scripts なのでコンソールなしで起動する。`--port N` のみ)。uvicorn をスレッドで動かし、メインスレッドは pystray。ミューテックスで二重起動を防ぐ。
- `src/noct_launch/static/index.html`: UI のすべて。素の JS でビルド不要。`/api/programs` を2秒ごとにポーリングする。

## テストの書き方

- テストを追加するときは、テスト関数の docstring に、そのテストを追加した意図を日本語で書く。何を確認するかの言い換えではなく、何を守りたいのか(防ぎたい不具合・保ちたい仕様)が分かるように書く。
- テストの内容を変えたときは、docstring も合わせて直す。

## 決定事項(相談なしに覆さない)

- スコープ:
  - 範囲内: アプリの登録・編集・削除 / 起動・停止・再起動 / 状態表示 / ツリー単位の統計 / ログ / カスタム型の項目(仮想環境など)
  - **意図的に範囲外**: 異常終了時の自動再起動 / Windows ログオン時の自動起動
- ランチャーを終了しても(強制終了でも)、管理下のプログラムは止めない。子は専用コンソール(`CREATE_NO_WINDOW`)で起動し、Job Object にも入れない。実行中の子の PID とプロセス作成時刻を `runs.json` に保存し、次の起動時に作成時刻まで一致したものだけに再接続する(PID の使い回しで無関係なプロセスを操作しないため)。
- 要件は `REQUIREMENTS.md` を正とする。方針を変えるときは先に更新する。
- セキュリティ: `127.0.0.1` のみにバインドする。ミドルウェアが localhost 以外の `Host`(DNS rebinding 対策)と localhost 以外の `Origin`(CSRF 対策)を拒否する。任意のコマンドを実行できるアプリなので、どちらのチェックも外さない。
  - 加えて、起動ごとにランダムなトークンを発行する(Jupyter 方式。メモリ上のみでファイルには書かない)。`/?token=...` で開くと HttpOnly・SameSite=Strict の Cookie に交換し、以降は Cookie のないリクエストを 401 にする。ランチャーを再起動すると以前の URL・Cookie は無効になる。
- `command` は1つの文字列のまま `Popen` に渡す(Windows のコマンドライン解釈に従い、シェルは使わない)。

## はまりどころ

プロセス制御やコンソール周りの細かい事情は、該当コード(`manager.py` の `start` / `stop` / `_sample_one`、`tray.py`、`app.py` のミドルウェア、テスト)のコメントに書いてある。ここにはコードの外の注意だけを置く。

- `uv run` を `TerminateProcess` で終了しても、その子の Python は生き残る。テスト用スクリプトから `uv run` でサーバーを起動した場合は、`uv` の PID ではなく、ポートを listen している PID を kill すること。
