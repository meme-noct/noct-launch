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
from .core.manager import prepare_home
from .core.paths import DataPaths, HomeError
from .opener import open_when_ready

MUTEX_NAME = "Local\\noct-launch-tray"
OPEN_EVENT_NAME = "Local\\noct-launch-tray-open"
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 0x102
ERROR_ALREADY_EXISTS = 183
MB_ICONERROR = 0x10


def redirect_std_streams(paths: DataPaths) -> None:
    """pythonw では stdout / stderr が None になるので、ログファイルに向ける。"""
    if sys.stdout is not None and sys.stderr is not None:
        return
    path = paths.tray_log
    path.parent.mkdir(parents=True, exist_ok=True)
    # プロセス終了まで開いたままにする
    log = open(path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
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

    # use_last_error=True: GetLastError は ctypes 経由で呼ぶと間の処理で値が変わりうるので、
    # 呼び出し直後のエラーコードを ctypes に保存させ、get_last_error() で読む
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateEventW.restype = ctypes.c_void_p
    kernel32.SetEvent.argtypes = [ctypes.c_void_p]
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]

    # Event, Mutexのハンドルは、Windowsではプロセス終了時に自動でクローズされる。
    # このため、それらのハンドルをプロセス終了時まで保持し、コード上で閉じていない。

    # 「UIを開く」イベント。起動済みのインスタンスのトークンは新しいほうからは
    # 知りようがない(ファイルに書かない方針)ので、起動済みの側にトークン付きで開かせる。
    # 先に作っておけば、先行側が待ち始める前に合図しても取りこぼさない(自動リセット)。
    #
    # 重複起動した場合は登録済みのイベントを指すハンドルが返ってくる。
    # すべてのハンドルが閉じられると、イベントは自動的に破棄される。
    open_event = kernel32.CreateEventW(None, False, False, OPEN_EVENT_NAME)
    if not open_event:
        # イベント生成失敗。不審なので自動復旧せず止める
        raise ctypes.WinError(ctypes.get_last_error())

    # 二重起動防止
    mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.SetEvent(open_event)
        return

    # 「UIを開く」でも常にトークン付きで開く(Cookie が消えていても入れるように)
    url = login_url(args.port)

    # tray.log を開く前に行う(旧構成の tray.log を log/ に移すため)。
    # 失敗はまだ tray.log に書けず、コンソールもないので、ダイアログで知らせる
    try:
        paths, _ = prepare_home()
    except HomeError as e:
        ctypes.windll.user32.MessageBoxW(None, str(e), "noct-launch", MB_ICONERROR)
        return
    redirect_std_streams(paths)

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
        # 重複起動を検知した場合、新しいプロセスからのシグナルでUIを開く
        while not server.should_exit:
            result = kernel32.WaitForSingleObject(open_event, 500)
            if result == WAIT_OBJECT_0:
                open_ui()
            elif result != WAIT_TIMEOUT:
                # WAIT_FAILED など。
                # 再試行すると想定より短い待ち時間でループしてCPUに負荷をかけるので
                # 例外にして待ち受けを止める
                # (スレッドの例外は tray.log に出る。ランチャー本体は動き続ける)
                raise ctypes.WinError(ctypes.get_last_error())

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
