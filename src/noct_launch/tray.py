"""タスクトレイ常駐版のエントリポイント(コンソールなしで起動する用)。"""

import argparse
import ctypes
import sys
import threading
import webbrowser

import pystray
import uvicorn
from PIL import Image, ImageDraw

from .app import login_url
from .core.manager import default_home
from .opener import open_when_ready

MUTEX_NAME = "Local\\noct-launch-tray"
OPEN_EVENT_NAME = "Local\\noct-launch-tray-open"
WAIT_OBJECT_0 = 0
ERROR_ALREADY_EXISTS = 183


def redirect_std_streams() -> None:
    """pythonw では stdout / stderr が None になるので、ログファイルに向ける。"""
    if sys.stdout is not None and sys.stderr is not None:
        return
    home = default_home()
    home.mkdir(parents=True, exist_ok=True)
    # プロセス終了まで開いたままにする
    log = open(home / "tray.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
    if sys.stdout is None:
        sys.stdout = log
    if sys.stderr is None:
        sys.stderr = log


def make_icon() -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 2, 61, 61), radius=12, fill=(30, 41, 59, 255))
    # 再生マーク(ランチャーらしく)
    d.polygon([(24, 16), (24, 48), (50, 32)], fill=(250, 204, 21, 255))
    return img


def main() -> None:
    ap = argparse.ArgumentParser(prog="noct-launch-tray")
    ap.add_argument("--port", type=int, default=29831)
    args = ap.parse_args()
    # 二重起動防止(ハンドルはプロセス終了まで保持する)
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateEventW.restype = ctypes.c_void_p
    kernel32.SetEvent.argtypes = [ctypes.c_void_p]
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    # 「UIを開いて」の合図。起動済みのインスタンスのトークンは新しいほうからは
    # 知りようがない(ファイルに書かない方針)ので、起動済みの側にトークン付きで開かせる。
    # 先に作っておけば、先行側が待ち始める前に合図しても取りこぼさない(自動リセット)
    open_event = kernel32.CreateEventW(None, False, False, OPEN_EVENT_NAME)
    mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        kernel32.SetEvent(open_event)
        return

    # 「UIを開く」でも常にトークン付きで開く(Cookie が消えていても入れるように)
    url = login_url(args.port)

    redirect_std_streams()

    # loopback のみ: 任意コマンドを実行できるアプリなので。
    # log_config=None: pythonw では sys.stdout / stderr が None になり、
    # uvicorn の既定ログ設定が isatty() を呼んで落ちる(出力は tray.log へ)
    config = uvicorn.Config(
        "noct_launch.app:app",
        host="127.0.0.1",
        port=args.port,
        log_level="warning",
        log_config=None,
    )
    server = uvicorn.Server(config)
    # シグナルハンドラはメインスレッド専用なので、スレッド実行では無効化する
    server.install_signal_handlers = lambda: None
    thread = threading.Thread(target=server.run, name="uvicorn")
    thread.start()
    open_when_ready(server, url)

    def open_ui(icon: pystray.Icon | None = None, item=None) -> None:
        webbrowser.open(url)

    def watch_open_event() -> None:
        # 2つ目の起動からの合図でUIを開く。終了時に止まるよう短い間隔で待つ
        while not server.should_exit:
            if kernel32.WaitForSingleObject(open_event, 500) == WAIT_OBJECT_0:
                open_ui()

    threading.Thread(target=watch_open_event, name="open-event", daemon=True).start()

    def quit_app(icon: pystray.Icon, item=None) -> None:
        # 管理下のユニットは止めずに終了する(lifespan 参照)
        server.should_exit = True
        thread.join()
        icon.stop()

    icon = pystray.Icon(
        "noct-launch",
        make_icon(),
        "noct-launch",
        menu=pystray.Menu(
            pystray.MenuItem("UIを開く", open_ui, default=True),
            pystray.MenuItem("終了", quit_app),
        ),
    )
    try:
        icon.run()
    finally:
        server.should_exit = True
        thread.join()
        del mutex


if __name__ == "__main__":
    main()
