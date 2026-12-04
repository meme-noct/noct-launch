# カスタム型のテンプレート(custom-templates.toml)

カスタム型の追加・編集画面にある「テンプレート」の定義です。テンプレートを選び、必要な値を入力して「適用」すると、各コマンド欄にコマンドがコピーされます。適用後は自由に書き換えられます。どのテンプレートを使ったかは保存しません。

コマンドの取り決めと `programs.json` の形式は [custom-commands.md](custom-commands.md) を参照してください。

## 置き場所と読み込み

- デフォルトテンプレート: `src/noct_launch/custom/default_templates.toml`。書き換えないでください。
- ユーザーテンプレート: `data/custom-templates.toml`(`NOCT_LAUNCH_HOME` を設定している場合は、そのフォルダの `custom-templates.toml`)。
- 文字コードは UTF-8 です(BOM はあってもなくてもかまいません)。
- 追加・編集画面を開くたびにリロードされます。ランチャーの再起動は不要です。
- 不正なものがあっても、そのテンプレートだけを無視して続行します。
  - ファイル全体が TOML・UTF-8 として読めない: そのファイルを丸ごと無視します(デフォルトテンプレートは使えます)。
  - `id` がない、`commands` に空でないコマンドが1つもない、`name` が不正: そのテンプレート(`name` の場合はその placeholder)を無視します。
  - 未知のキー、型が違う値、`commands` の未知のコマンド名: そのキーを無視します。
  - コマンドで使っている `{{名前}}` が placeholder に宣言されていない: 置換されません(打ち間違いに気づけるよう警告します)。

## 形式

TOML です。テンプレート1つが `[[template]]` です。

| キー | 内容 |
|---|---|
| `id` | 必須。テンプレートの識別子。同じ `id` が既定にあれば、それを置き換える |
| `label` | 選択肢に表示する名前。省略すると `id` |
| `[[template.placeholder]]` | 入力欄(変数)。いくつでも。下表 |
| `[template.commands]` | コマンドの既定値。キーは `start` / `stop` / `restart` / `status` / `stats` / `terminal` / `log`([custom-commands.md](custom-commands.md))。省略したキーは空欄になる。1つ以上は必要 |

### placeholder

項目ごとに異なる値を、利用者が入力するためのものです。

| キー | 内容 |
|---|---|
| `name` | 必須。英数字と `_`(先頭は数字以外)。テンプレート内で重複しない |
| `label` | 入力欄の見出し。省略すると `name` |
| `required` | `true`(既定)なら、空欄のまま適用できない。`false` なら空でもよく、空のときは `pattern` を検証せず、`{{名前}}` を空文字列に置き換える |
| `default` | 入力欄の初期値 |
| `example` | 入力欄が空のときに薄く表示する入力例 |
| `pattern` | 入力値の検証用の正規表現(**ブラウザの JavaScript の正規表現**。デフォルトでは部分一致。全体に一致させるには `^` と `$` を使う)。省略すると検証しない |
| `error` | `pattern` に合わなかったときのメッセージ。省略すると定型文 |

- 適用するときは、入力値の前後の空白を除きます。
- `required = false` でない placeholder は、空欄だと適用できません。空のままだと `wsl -d  -e ...` のように不正なコマンドになるパターン用です。
- `required = false` の値をコマンドの引数の途中に使うと、空のときに空白が2つ並びます(例: `docker run {{opts}} img` → `docker run  img`)。コマンドの解釈では1つの区切りとして扱われるので、通常は問題ありません。
- 値はそのままコマンド文字列に埋め込まれ、シェルは通りません。引用符などでコマンドが壊れたり、意図しないコマンドになったりしないよう、`pattern` で絞ってください。

### コマンド中の `{{名前}}`

- `commands` の中の `{{名前}}` が、適用するときに入力値へ置き換わります。空白は入れません(`{{ name }}` は置換されません)。
- 置換するのは、宣言した `name` だけです。docker の `{{.State.Status}}` のような他の `{{...}}` はそのまま残ります。
- 値の中にある `{{...}}` は再度は置換されません。

### 書き方のコツ

コマンドには `\`・`"`・`'`・`$` がたくさん出てきます。TOML のリテラル文字列(`'...'` と `'''...'''`)はエスケープを解釈しないので、そのまま書けます。`'` を含むときは `'''...'''` を使います(その中に `'''` は書けません)。

## 例

```toml
[[template]]
id = "docker-compose"
label = "WSL 上の docker compose"

  [[template.placeholder]]
  name = "distro"
  label = "WSL のディストロ名"
  default = "Ubuntu"
  pattern = '^[A-Za-z0-9_.-]+$'
  error = "英数字と _ . - だけにしてください"

  [[template.placeholder]]
  name = "dir"
  label = "compose.yaml のあるディレクトリ(WSL 内のパス)"
  example = "/home/me/app"
  pattern = '^/[A-Za-z0-9_./-]+$'

  [template.commands]
  start = 'wsl -d {{distro}} --cd {{dir}} -e docker compose up -d'
  stop = 'wsl -d {{distro}} --cd {{dir}} -e docker compose down'
```
