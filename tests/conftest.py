import sys
import time

import pytest

from noct_launch import manager
from noct_launch.manager import Manager, ProgramIn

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


@pytest.fixture(autouse=True)
def _short_stop_timeout(monkeypatch):
    """停止待ちの30秒を縮める。SLEEPER などは CTRL_BREAK で止まらず、
    毎回の停止テストが 30 秒待たされてテスト全体が極端に遅くなるのを防ぐ。
    """
    monkeypatch.setattr(manager, "STOP_TIMEOUT", 0.5)


def prog(command: str, **kw) -> ProgramIn:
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
