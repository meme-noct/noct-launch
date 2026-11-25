import argparse
import threading
import webbrowser

import uvicorn


def main() -> None:
    ap = argparse.ArgumentParser(prog="noct-lunch")
    ap.add_argument("--port", type=int, default=29831)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    if not args.no_browser:
        threading.Timer(
            1.0, webbrowser.open, [f"http://127.0.0.1:{args.port}/"]
        ).start()
    # bind loopback only: this tool can run arbitrary commands
    uvicorn.run(
        "noct_lunch.app:app", host="127.0.0.1", port=args.port, log_level="warning"
    )


if __name__ == "__main__":
    main()
