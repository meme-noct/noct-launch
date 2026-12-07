# noct-launch

Windows 専用の、常駐 CLI プログラムや仮想環境のランチャー

## 主な機能

- タスクトレイへの常駐
- CLI プログラムの起動・停止・再起動
  - ランチャーを終了しても、起動中のプロセスは止まりません。次にランチャーを起動すると、動き続けているプロセスを引き継ぎます。
- コンソールログの表示
- プロセスツリー単位の CPU使用率・メモリ消費量の表示
- カスタム型のユニット: 仮想環境やリモート環境の管理向け。起動・停止・状態表示をカスタムコマンドで管理できる。Docker, Hyper-V 用のテンプレートつき。詳細は [docs/custom-commands.md](docs/custom-commands.md)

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


## 設定

データの保存先は規定では `~/AppData/Local/noct-launch` になります。
環境変数もしくはリポジトリルートの.envの `NOCT_LAUNCH_HOME` で変更できます。

カスタム型のタイムアウトや取得間隔を変えたいときは、データフォルダの `config/settings.toml` を編集します(ランチャー再起動で反映)。設定できるキーと既定値は [docs/settings.md](docs/settings.md) を参照してください。

```toml
[custom]
op_timeout = 300   # 起動・停止・再起動コマンドのタイムアウト(秒。既定 180)
```

## 保存するデータ

- `config`
  - `settings.toml`: ランチャー全体設定
  - `custom-templates.toml`: カスタム型のユーザーテンプレート
  - `units.json`: ユニット設定
  - `groups.json`: グループ設定
- `log`
  - `units/<id>.YYYY-MM-DD_HHMMSS.log`: ユニットログ。起動する毎に新しいファイルを作成し、最終更新から7日を過ぎたものは削除
  - `operations.log`: 各ユニットの設定変更や、起動/停止/再起動/ターミナル起動についてのログ
  - `denied.log`: サーバーが弾いたリクエストのログ
    - 注意: 外部からの不正なアクセスやマルウェアの侵入がなくても、トークン期限切れ等でも記録されます
  - `tray.log`: タスクトレイ常駐時のみ、ランチャー本体のコンソール出力
- `runs.json`: 実行情報

## 開発

```powershell
uv run pytest -q          # テスト(実際にプロセスを起動するので Windows 専用)
npm test                  # UI の JS のテスト(Node 22 以上。npm install は不要)
uv run ruff check .       # Lint(--fix で自動修正)
uv run ruff format .      # 整形
```

フロントエンドはピュアJS(ES modules)で、ビルドは不要です。

Node.js はテストのみに利用しており、ランチャーの実行には必要ありません。

## 注意

任意のコマンドを実行できるアプリなので、`127.0.0.1` にのみバインドし、起動ごとにランダムで生成されたトークンで認証しています。

待ち受けIPアドレスおよびポートを外部に公開しないでください。

## ライセンス

[MIT License](LICENSE)

### 同梱しているサードパーティのコード

- [morphdom](https://github.com/patrick-steele-idem/morphdom)(MIT License、Copyright (c) Patrick Steele-Idem)
  - `src/noct_launch/static/morphdom.js` に、ライセンス全文とともにそのまま同梱しています。
