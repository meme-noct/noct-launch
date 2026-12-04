import itertools
import sys
import time

import pytest

from noct_launch import manager
from noct_launch.manager import Manager
from noct_launch.models import ProgramIn

PY = f'"{sys.executable}"'

# Commands used as managed programs. Kept on one line (no newlines in cmdline).
SLEEPER = f'{PY} -c "import time; [time.sleep(1) for _ in iter(int, 1)]"'
TREE = (
    f'{PY} -c "import subprocess,sys,time; '
    f"subprocess.Popen([sys.executable,'-c','import time; time.sleep(600)']); "
    f"print('hello', flush=True); time.sleep(600)\""
)
EXIT0 = f"{PY} -c \"print('bye')\""
EXIT3 = f'{PY} -c "import sys; sys.exit(3)"'
# CTRL_BREAK を受けたら印を出して正常終了する(穏やかな停止が届いたかの確認用)
BREAKABLE = (
    f'{PY} -c "import signal,sys,time; '
    f"signal.signal(signal.SIGBREAK, lambda *a: (print('got break', flush=True), "
    f"sys.exit(0))); print('ready', flush=True); "
    f'[time.sleep(0.1) for _ in iter(int, 1)]"'
)


@pytest.fixture(autouse=True)
def _short_stop_timeout(monkeypatch):
    """停止待ちの30秒を縮める。CTRL_BREAK が届かない・無視するプログラムがあると、
    停止テストのたびに 30 秒待たされてテスト全体が極端に遅くなるのを防ぐ。
    """
    monkeypatch.setattr(manager, "STOP_TIMEOUT", 0.5)


_ids = itertools.count()


def new_id() -> str:
    """テスト用の重複しない id(id は必須で、利用者が決めるもののため)。"""
    return f"t{next(_ids)}"


def prog(command: str, **kw) -> ProgramIn:
    kw.setdefault("id", new_id())
    return ProgramIn(name=kw.pop("name", "t"), command=command, **kw)


def wait_until(pred, timeout: float = 10.0, interval: float = 0.1):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if v := pred():
            return v
        time.sleep(interval)
    raise AssertionError("condition not met in time")


@pytest.fixture
def mgr(tmp_path):
    m = Manager(tmp_path)
    yield m
    m.stop_all()
