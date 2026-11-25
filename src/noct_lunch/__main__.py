import argparse

import uvicorn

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
    if not args.no_browser:
        open_when_ready(server, f"http://127.0.0.1:{args.port}/")
    server.run()


if __name__ == "__main__":
    main()
