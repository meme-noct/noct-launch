"""タスクトレイ常駐版のエントリポイント(コンソールなしで起動する用)。"""

import argparse
import ctypes
import sys
import threading
import webbrowser
from collections.abc import Callable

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


class SingleInstance:
    """二重起動の防止と、あとから起動されたプロセスからの「UIを開く」シグナルの処理。

    起動済みのインスタンスのトークンは、あとから起動したほうからは知りようがない
    (ファイルに書かない方針)。そこで、あとから起動したほうは名前付きイベントでシグナルだけ送り、
    起動済みの側にトークン付きで開かせる。

    イベント・ミューテックスのハンドルは、プロセスの終了時に Windows が閉じるので、
    明示的には閉じない。プロセス終了まで保持する。
    """

    def __init__(self) -> None:
        # use_last_error=True: GetLastError は ctypes 経由で呼ぶと間の処理で値が変わりうるので、
        # 呼び出し直後のエラーコードを ctypes に保存させ、get_last_error() で読む
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.restype = ctypes.c_void_p
        k.CreateEventW.restype = ctypes.c_void_p
        k.SetEvent.argtypes = [ctypes.c_void_p]
        k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        self._k = k

        # イベントはミューテックスより先に作る。先行側が待ち始める前に合図しても
        # 取りこぼさない(自動リセット)。二重起動のときは既存のイベントのハンドルが返る
        self._open_event = k.CreateEventW(None, False, False, OPEN_EVENT_NAME)
        if not self._open_event:
            # イベント生成失敗。不審なので自動復旧せず止める
            raise ctypes.WinError(ctypes.get_last_error())
        self._mutex = k.CreateMutexW(None, False, MUTEX_NAME)
        self.is_first = ctypes.get_last_error() != ERROR_ALREADY_EXISTS

    def request_open(self) -> None:
        """起動済みのインスタンスに、UI を開くようシグナルを送る(二重起動した側が呼ぶ)。"""
        self._k.SetEvent(self._open_event)

    def serve_open_requests(
        self, open_ui: Callable[[], None], should_stop: Callable[[], bool]
    ) -> None:
        """シグナルが来るたびに open_ui を呼ぶ。should_stop が真になるまで続ける(スレッドで動かす)。"""
        while not should_stop():
            result = self._k.WaitForSingleObject(self._open_event, 500)
            if result == WAIT_OBJECT_0:
                open_ui()
            elif result != WAIT_TIMEOUT:
                # WAIT_FAILED など。
                # 再試行すると想定より短い待ち時間でループしてCPUに負荷をかけるので
                # 例外にして待ち受けを止める
                # (スレッドの例外は tray.log に出る。ランチャー本体は動き続ける)
                raise ctypes.WinError(ctypes.get_last_error())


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


def start_server(port: int) -> tuple[uvicorn.Server, threading.Thread]:
    """uvicorn を別スレッドで起動する(メインスレッドは pystray が使う)。"""
    # loopback のみ: 任意コマンドを実行できるアプリなので。
    # log_config=None: pythonw では sys.stdout / stderr が None になり、
    # uvicorn の既定ログ設定が isatty() を呼んで落ちる(出力は tray.log へ)
    config = uvicorn.Config(
        "noct_launch.app:app",
        host="127.0.0.1",
        port=port,
        log_level="warning",
        log_config=None,
    )
    server = uvicorn.Server(config)
    # シグナルハンドラはメインスレッド専用なので、スレッド実行では無効化する
    server.install_signal_handlers = lambda: None
    thread = threading.Thread(target=server.run, name="uvicorn")
    thread.start()
    return server, thread


def make_icon() -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 2, 61, 61), radius=12, fill=(30, 41, 59, 255))
    # 再生マーク(ランチャーらしく)
    d.polygon([(24, 16), (24, 48), (50, 32)], fill=(250, 204, 21, 255))
    return img


def run_tray(open_ui: Callable[[], None]) -> None:
    """トレイアイコンを出し、「終了」が選ばれるまでメインスレッドで動く。"""
    icon = pystray.Icon(
        "noct-launch",
        make_icon(),
        "noct-launch",
        menu=pystray.Menu(
            # pystray は引数の少ない関数も受け付ける(足りない引数を省いて呼ぶ)
            pystray.MenuItem("UIを開く", open_ui, default=True),
            # icon.run() から戻り、main の finally でサーバーを止める
            pystray.MenuItem("終了", lambda icon: icon.stop()),
        ),
    )
    icon.run()


def main() -> None:
    ap = argparse.ArgumentParser(prog="noct-launch-tray")
    ap.add_argument("--port", type=int, default=29831)
    args = ap.parse_args()

    instance = SingleInstance()
    if not instance.is_first:
        instance.request_open()
        return

    # tray.log を開く前に行う(旧構成の tray.log を log/ に移すため)。
    # 失敗はまだ tray.log に書けず、コンソールもないので、ダイアログで知らせる
    try:
        paths = prepare_home()
    except HomeError as e:
        ctypes.windll.user32.MessageBoxW(None, str(e), "noct-launch", MB_ICONERROR)
        return
    redirect_std_streams(paths)

    # 「UIを開く」でも常にトークン付きで開く(Cookie が消えていても入れるように)
    url = login_url(args.port)

    def open_ui() -> None:
        webbrowser.open(url)

    server, thread = start_server(args.port)
    open_when_ready(server, url)
    threading.Thread(
        target=instance.serve_open_requests,
        args=(open_ui, lambda: server.should_exit),
        name="open-event",
        daemon=True,
    ).start()
    try:
        run_tray(open_ui)
    finally:
        # 管理下のユニットは止めずに終了する(lifespan 参照)
        server.should_exit = True
        thread.join()


if __name__ == "__main__":
    main()
