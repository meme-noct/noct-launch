import argparse
import sys

import uvicorn

# uvicorn が文字列 "noct_launch.app:app" で読み込むのと同じモジュールなので、TOKEN も同じ
from noct_launch.app import login_url
from noct_launch.core.manager import prepare_home
from noct_launch.core.paths import HomeError
from noct_launch.opener import open_when_ready


def main() -> None:
    ap = argparse.ArgumentParser(prog="noct-launch")
    ap.add_argument("--port", type=int, default=29831)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    # データフォルダの問題(.env の誤り・旧構成からの移行の失敗)は、uvicorn の
    # トレースバックに埋もれないよう、サーバーを起動する前にメッセージだけ出して止める
    try:
        prepare_home()
    except HomeError as e:
        sys.exit(f"noct-launch: {e}")

    # bind loopback only: this tool can run arbitrary commands
    config = uvicorn.Config(
        "noct_launch.app:app", host="127.0.0.1", port=args.port, log_level="warning"
    )
    server = uvicorn.Server(config)
    url = login_url(args.port)
    # ブラウザを閉じた後や別のブラウザで開き直せるよう、トークン付き URL を表示しておく
    print(f"noct-launch: {url}", flush=True)
    if not args.no_browser:
        open_when_ready(server, url)
    server.run()


if __name__ == "__main__":
    main()
