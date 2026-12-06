"""カスタム型のコマンドの補助(custom/commands.py)のテスト: メトリクスコマンドの出力の解釈。"""

import pytest

from noct_launch.custom import commands


@pytest.mark.parametrize(
    "text, expected",
    [
        ('{"cpu": 3, "mem": 1024}', (3.0, 1024)),
        ('{"cpu": "0.00%", "mem": "0B / 0B"}', (0.0, 0)),
        ('{"mem": "512 MiB", "extra": 1}', (None, 512 * 2**20)),
        ('{"cpu": 1.5, "mem": "2kB"}', (1.5, 2000)),
        ('\n{"cpu": 7}\nignored', (7.0, None)),
        # 解釈できないものは無視する(表示しない)
        ('{"cpu": true, "mem": -1}', (None, None)),
        ('{"cpu": "abc", "mem": "1 parsec"}', (None, None)),
        ("[1, 2]", (None, None)),
        ("not json", (None, None)),
        ("", (None, None)),
    ],
)
def test_parse_metrics(text, expected):
    """メトリクスコマンドの取り決め(1行目の JSON、cpu は %・mem はバイト、単位付き文字列も可)
    どおりに読み、壊れた出力でも落ちないこと。
    """
    assert commands.parse_metrics(text) == expected
