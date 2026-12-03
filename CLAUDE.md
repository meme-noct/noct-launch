# noct-launch

個人用・Windows専用の常駐CLIプログラム用ランチャー。設定済みのコマンドを起動・停止・再起動し、プロセスツリーのCPU・メモリ・ログをブラウザUIで見られる。

# アプリケーション詳細

## コマンド

- 起動: `uv run noct-launch`(http://127.0.0.1:29831/ が開く。`--port N` でポート変更、`--no-browser` でブラウザを開かない)
- テスト: `uv run pytest -q`。実際にプロセスを起動するので Windows 上でしか動かない。
- Lint / 整形: `uv run ruff check .` と `uv run ruff format .`(dev 依存。`--fix` で自動修正)
- データ: `<repo>/data`(`programs.json` と `logs/<id>.YYYY-MM-DD.log`。日次で分け、14日で削除)。環境変数 `NOCT_LAUNCH_HOME` で変更できる。

## 構成

- `src/noct_launch/manager.py`: 中核。プログラム定義の保存・読み込み、プロセスの起動・停止、CPU・メモリの計測、ログ末尾の読み出し。`RLock` でスレッドセーフにしてある。デーモンスレッド(`sampler_loop`)が実行中のプログラムを2秒ごとに計測する。
- `src/noct_launch/jobobject.py`: ctypes による Job Object(`KILL_ON_JOB_CLOSE`)。ランチャーが強制終了されても、配下のプログラムが道連れで終了する。
- `src/noct_launch/app.py`: FastAPI の薄い層と、Host / Origin をチェックするミドルウェア。
- `src/noct_launch/tray.py`: タスクトレイ常駐版(`noct-launch-tray`、gui-scripts なのでコンソールなしで起動する。`--port N` のみ)。uvicorn をスレッドで動かし、メインスレッドは pystray。ミューテックスで二重起動を防ぐ。
- `src/noct_launch/static/index.html`: UI のすべて。素の JS でビルド不要。`/api/programs` を2秒ごとにポーリングする。

## テストの書き方

- テストを追加するときは、テスト関数の docstring に、そのテストを追加した意図を日本語で書く。何を確認するかの言い換えではなく、何を守りたいのか(防ぎたい不具合・保ちたい仕様)が分かるように書く。
- テストの内容を変えたときは、docstring も合わせて直す。

## 決定事項(相談なしに覆さない)

- スコープ:
  - 範囲内: アプリの登録・編集・削除 / 起動・停止・再起動 / 状態表示 / ツリー単位の統計 / ログ
  - **意図的に範囲外**: 異常終了時の自動再起動 / Windows ログオン時の自動起動
- ランチャー終了時は、管理下のプログラムも停止する(lifespan の `stop_all` と Job Object の両方で担保)。取り残されたプロセスへの再接続はしない。
- セキュリティ: `127.0.0.1` のみにバインドする。ミドルウェアが localhost 以外の `Host`(DNS rebinding 対策)と localhost 以外の `Origin`(CSRF 対策)を拒否する。任意のコマンドを実行できるアプリなので、どちらのチェックも外さない。
  - 加えて、起動ごとにランダムなトークンを発行する(Jupyter 方式。メモリ上のみでファイルには書かない)。`/?token=...` で開くと HttpOnly・SameSite=Strict の Cookie に交換し、以降は Cookie のないリクエストを 401 にする。ランチャーを再起動すると以前の URL・Cookie は無効になる。
- `command` は1つの文字列のまま `Popen` に渡す(Windows のコマンドライン解釈に従い、シェルは使わない)。

## はまりどころ

プロセス制御やコンソール周りの細かい事情は、該当コード(`manager.py` の `start` / `stop` / `_sample_one`、`tray.py`、`app.py` のミドルウェア、テスト)のコメントに書いてある。ここにはコードの外の注意だけを置く。

- `uv run` を `TerminateProcess` で終了しても、その子の Python は生き残る。テスト用スクリプトから `uv run` でサーバーを起動した場合は、`uv` の PID ではなく、ポートを listen している PID を kill すること。
