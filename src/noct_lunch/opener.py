import threading
import time
import webbrowser

import uvicorn


def open_when_ready(server: uvicorn.Server, url: str, timeout: float = 30.0) -> None:
    """サーバーの起動完了を待って、既定のブラウザで url を開く。"""

    def wait_and_open() -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if server.started:
                webbrowser.open(url)
                return
            if server.should_exit:
                return
            time.sleep(0.1)

    threading.Thread(target=wait_and_open, name="open-browser", daemon=True).start()
