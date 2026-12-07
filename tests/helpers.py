"""テストで共有する定数と補助関数(フィクスチャは conftest.py)。"""

import itertools
import sys
import time
from pathlib import Path

from noct_launch.core.models import Commands, UnitIn

# ---- CLI 型ユニットのコマンドとして使うもの ----------------------------------


PY = f'"{sys.executable}"'


SLEEPER = f'{PY} -c "import time; [time.sleep(1) for _ in iter(int, 1)]"'


TREE = (
    f'{PY} -c "import subprocess,sys,time; '
    f"subprocess.Popen([sys.executable,'-c','import time; time.sleep(600)']); "
    f"print('hello', flush=True); time.sleep(600)\""
)


EXIT0 = f"{PY} -c \"print('bye')\""


EXIT3 = f'{PY} -c "import sys; sys.exit(3)"'


BREAKABLE = (
    f'{PY} -c "import signal,sys,time; '
    f"signal.signal(signal.SIGBREAK, lambda *a: (print('got break', flush=True), "
    f"sys.exit(0))); print('ready', flush=True); "
    f'[time.sleep(0.1) for _ in iter(int, 1)]"'
)


_ids = itertools.count()


def new_id() -> str:
    """テスト用の重複しない id(id は必須で、利用者が決めるもののため)。"""
    return f"t{next(_ids)}"


def unit(command: str, **kw) -> UnitIn:
    kw.setdefault("id", new_id())
    return UnitIn(name=kw.pop("name", "t"), command=command, **kw)


def write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """親フォルダ(データフォルダの config/ など)がまだなくても書けるようにして書く。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding=encoding)


def wait_until(pred, timeout: float = 10.0, interval: float = 0.1):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if v := pred():
            return v
        time.sleep(interval)
    raise AssertionError("condition not met in time")


# ---- カスタム型 --------------------------------------------------------------


def pyc(code: str) -> str:
    """python -c のコマンド文字列(code に " は使えない)。"""
    return f'{PY} -c "{code}"'


def custom_unit(cmds: dict, id: str | None = None, **kw) -> UnitIn:
    return UnitIn(
        id=id or new_id(),
        name="vm",
        kind="custom",
        commands=Commands(**{**cmds, **kw}),
    )


def wait_not_busy(mgr, unit_id, timeout: float = 10.0):
    """操作のコマンドが終わる(busy でなくなる)まで待ち、その時点の状態を返す。

    wait_idle と違い、「起動中」「停止中」の待ちは待たない。
    """
    return wait_until(
        lambda: (s := mgr.status(unit_id))["busy"] is False and s, timeout=timeout
    )


def wait_idle(mgr, unit_id):
    """操作が終わり、「起動中」「停止中」の待ちも終わるまで待つ。"""
    return wait_until(
        lambda: (
            (s := mgr.status(unit_id))["state"]
            not in ("starting", "stopping", "restarting")
            and s
        )
    )


METRICS_OK = "import json; print(json.dumps({'cpu': '12.5%', 'mem': '1.5GiB / 8GiB'}))"
