# noct-launch

Windows 専用の、常駐 CLI プログラム用ランチャー

## 主な機能

- タスクトレイへの常駐
- CLI プログラムの起動・停止・再起動
  - ランチャーを終了しても、起動中のプログラムは止まりません。次にランチャーを起動すると、動き続けているプログラムを引き継ぎます。
- コンソールログの表示
- プロセスツリー単位の CPU使用率・メモリ消費量の表示
- カスタム型の項目: 仮想環境やリモート環境の管理向け。起動・停止・状態表示をカスタムコマンドで管理できる。Docer, Hyper-V 用のテンプレートつき。詳細は [docs/custom-commands.md](docs/custom-commands.md)

## セットアップ

必要なもの: [uv](https://docs.astral.sh/uv/)(Python 本体は uv で入ります)

```powershell
git clone git@github.com:meme-noct/noct-launch.git
cd noct-launch
uv sync
```

## 実行

```powershell
uv run noct-launch
```

トークン付きの URL(`http://127.0.0.1:29831/?token=...`)がブラウザで開きます。同じ URL がコンソールにも表示されるので、別のブラウザで開くときはそれを使ってください。トークンは起動ごとに変わります。

| オプション | 内容 |
|---|---|
| `--port N` | ポートを変更する |
| `--no-browser` | ブラウザを自動で開かない |

### タスクトレイ版

リポジトリ直下の `noct-launch-tray.bat` で実行できます。

ポートを変えたい場合は bat 内の `ArgumentList` に `'--port','N'` を追記してください。

トレイアイコンのメニューから「UIを開く」「終了」ができます。ポート変更は `--port N` です。


## データの保存先

リポジトリ直下の `data/` に、プログラム定義(`programs.json`)、実行中のプログラムの記録(`runs.json`)、ログ(`logs/<id>.YYYY-MM-DD_HHMMSS.log`。起動ごとに分け、最終更新から7日を過ぎたものは削除)を保存します。環境変数 `NOCT_LAUNCH_HOME` で変更できます。

### ログ

以下のログを作成します.

- `data/logs/*`: 各コマンドのコンソールログ. 7日で削除
- `data/operations.log`: 各コマンドの設定変更や、起動/停止/再起動/ターミナル起動についてのログ
- `data/denied.log`: サーバーが弾いたリクエストのログ
  - 注意: 外部からの不正なアクセスやマルウェアの侵入がなくても、トークン期限切れ等でも記録されます
- `data/tray.log`: タスクトレイ常駐時のみ、ランチャー本体のコンソール出力

## 設定

カスタム型のタイムアウトや取得間隔を変えたいときは、`data/settings.toml`を編集します(ランチャー再起動で反映)。項目と既定値は [docs/settings.md](docs/settings.md) を参照してください。

```toml
[custom]
op_timeout = 300   # 起動・停止・再起動コマンドのタイムアウト(秒。既定 180)
```

## 開発

```powershell
uv run pytest -q          # テスト(実際にプロセスを起動するので Windows 専用)
npm test                  # UI の JS のテスト(Node 22 以上。npm install は不要)
uv run ruff check .       # Lint(--fix で自動修正)
uv run ruff format .      # 整形
```

UI は素の JS(ES modules)で、ビルドは不要です。Node はテストにだけ使い、ランチャーの実行には要りません。

## 注意

任意のコマンドを実行できるアプリなので、`127.0.0.1` にのみバインドし、起動ごとにランダムで生成されたトークンで認証しています。

待ち受けIPアドレスおよびポートを外部に公開しないでください。

## ライセンス

[MIT License](LICENSE)
