import argparse

import uvicorn

# uvicorn が文字列 "noct_lunch.app:app" で読み込むのと同じモジュールなので、TOKEN も同じ
from noct_lunch.app import login_url
from noct_lunch.opener import open_when_ready


def main() -> None:
    ap = argparse.ArgumentParser(prog="noct-lunch")
    ap.add_argument("--port", type=int, default=29831)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    # bind loopback only: this tool can run arbitrary commands
    config = uvicorn.Config(
        "noct_lunch.app:app", host="127.0.0.1", port=args.port, log_level="warning"
    )
    server = uvicorn.Server(config)
    url = login_url(args.port)
    # ブラウザを閉じた後や別のブラウザで開き直せるよう、トークン付き URL を表示しておく
    print(f"noct-lunch: {url}", flush=True)
    if not args.no_browser:
        open_when_ready(server, url)
    server.run()


if __name__ == "__main__":
    main()
