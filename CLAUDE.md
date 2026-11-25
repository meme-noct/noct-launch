# noct-lunch

個人用・Windows専用の常駐CLIプログラム用ランチャー。設定済みのコマンドを起動・停止・再起動し、プロセスツリーのCPU・メモリ・ログをブラウザUIで見られる。

# Constraints

- 開発者は日本人なので、チャットセッションでの報告やコードコメント等は日本語で行ってください。

# アプリケーション詳細

## コマンド

- 起動: `uv run noct-lunch`(http://127.0.0.1:8765/ が開く。`--port N` でポート変更、`--no-browser` でブラウザを開かない)
- テスト: `uv run pytest -q`。実際にプロセスを起動するので Windows 上でしか動かない。
- Lint / 整形: `uv run ruff check .` と `uv run ruff format .`(dev 依存。`--fix` で自動修正)
- データ: `~/.noct-lunch`(`programs.json` と `logs/<id>.log`)。環境変数 `NOCT_LUNCH_HOME` で変更できる。

## 構成

- `src/noct_lunch/manager.py`: 中核。プログラム定義の保存・読み込み、プロセスの起動・停止、CPU・メモリの計測、ログ末尾の読み出し。`RLock` でスレッドセーフにしてある。デーモンスレッド(`sampler_loop`)が実行中のプログラムを2秒ごとに計測する。
- `src/noct_lunch/jobobject.py`: ctypes による Job Object(`KILL_ON_JOB_CLOSE`)。ランチャーが強制終了されても、配下のプログラムが道連れで終了する。
- `src/noct_lunch/app.py`: FastAPI の薄い層と、Host / Origin をチェックするミドルウェア。
- `src/noct_lunch/static/index.html`: UI のすべて。素の JS でビルド不要。`/api/programs` を2秒ごとにポーリングする。

## 決定事項(相談なしに覆さない)

- スコープは(定義の登録・編集・削除、起動・停止・再起動、状態表示、ツリー単位の統計、ログ)。異常終了時の自動再起動と、Windows ログオン時の自動起動は**意図的に範囲外**。トレイアイコンもまだない。
- ランチャー終了時は、管理下のプログラムも停止する(lifespan の `stop_all` と Job Object の両方で担保)。取り残されたプロセスへの再接続はしない。
- セキュリティ: `127.0.0.1` のみにバインドする。ミドルウェアが localhost 以外の `Host`(DNS rebinding 対策)と localhost 以外の `Origin`(CSRF 対策)を拒否する。任意のコマンドを実行できるアプリなので、どちらのチェックも外さない。
- `command` は1つの文字列のまま `Popen` に渡す(Windows のコマンドライン解釈に従い、シェルは使わない)。Python の子プロセスがすぐログを出すように、`PYTHONUNBUFFERED=1` を注入している。

## はまりどころ

- 穏やかな停止は `CTRL_BREAK_EVENT` を送るが、子に届くのはランチャーにコンソールがあるとき(`uv run` で起動したとき)だけ。`pythonw` で動かすと何も起きず、`stop_timeout` だけ待ってから強制終了になる。`CREATE_NO_WINDOW` は、ランチャーにコンソールがないときだけ付ける。
- 停止処理では、シグナルを送る**前に**ツリー全体を記録しておき、残ったものを後から kill する。こうしないと、親が先に終了して孤児になった孫プロセスを取りこぼす。
- `cpu_percent(None)` は呼び出しをまたいで同じ `psutil.Process` オブジェクトを使う必要があるため、`Run.ps_cache` に保持している。CPU 使用率はコア数で割っている(タスクマネージャーと同じ、マシン全体に対する割合)。
- Windows の venv の `python.exe` は、実体のインタプリタを別プロセスで起動するランチャーにすぎない。そのため「python」1つでもプロセスが2つ以上に見える。テストでプロセス数を `>=` で比べているのはこのため。
- `uv run` を `TerminateProcess` で終了しても、その子の Python は生き残る。テスト用スクリプトから `uv run` でサーバーを起動した場合は、`uv` の PID ではなく、ポートを listen している PID を kill すること。
- TestClient には `base_url="http://127.0.0.1"` を指定すること。指定しないと Host チェックで 403 になる。
