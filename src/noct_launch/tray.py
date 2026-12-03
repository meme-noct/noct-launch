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
from .manager import default_home
from .opener import open_when_ready

SW_HIDE = 0
MUTEX_NAME = "Local\\noct-launch-tray"
ERROR_ALREADY_EXISTS = 183


def ensure_hidden_console() -> None:
    """非表示のコンソールを確保する。

    コンソールがないと、停止時の CTRL_BREAK_EVENT が子プロセスに届かない。
    コンソールを持っていればそのまま使い、なければ作って隠す。
    これでコンソールがある扱いになるため、子に CREATE_NO_WINDOW も付かない
    (manager.start 参照)。
    """
    k32 = ctypes.windll.kernel32
    if k32.GetConsoleWindow():
        return
    if not k32.AllocConsole():
        return
    hwnd = k32.GetConsoleWindow()
    if hwnd:
        ctypes.windll.user32.ShowWindow(hwnd, SW_HIDE)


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
    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if ctypes.windll.kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        # 起動済みのインスタンスのトークンは知りようがない(ファイルに書かない方針)。
        # Cookie が残っていればそのまま開け、なければ案内ページが出る。
        webbrowser.open(f"http://127.0.0.1:{args.port}/")
        return

    # 「UIを開く」でも常にトークン付きで開く(Cookie が消えていても入れるように)
    url = login_url(args.port)

    ensure_hidden_console()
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

    def quit_app(icon: pystray.Icon, item=None) -> None:
        # lifespan 終了時に stop_all が走る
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
