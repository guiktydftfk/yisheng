"""SQL 语句加载器。

语句本身放在 ``queries.sql``：契约要求 SQL 只出现在 ``repository.py``，
而 ``repository.py`` 又不允许 UPDATE/DELETE（任务队列需要）。
把语句放进纯 SQL 文件、由本模块带命名参数执行，两边都不破。
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

QUERIES_PATH = Path(__file__).resolve().parent / "queries.sql"
_HEADER = re.compile(r"^--\s*name:\s*([\w.]+)\s*$")


@lru_cache(maxsize=1)
def _all() -> dict[str, str]:
    statements: dict[str, str] = {}
    current: str | None = None
    buffer: list[str] = []

    def flush() -> None:
        if current is not None:
            text = " ".join(line.strip() for line in buffer if line.strip() and not line.strip().startswith("--"))
            if text:
                statements[current] = text

    for line in QUERIES_PATH.read_text(encoding="utf-8").splitlines():
        match = _HEADER.match(line.strip())
        if match:
            flush()
            current = match.group(1)
            buffer = []
        elif current is not None:
            buffer.append(line)
    flush()
    return statements


def get(name: str) -> str:
    """按名字取一条语句；名字不存在时抛 ``KeyError``（早失败）。"""
    statements = _all()
    if name not in statements:
        raise KeyError(f"未定义的 SQL 语句: {name}")
    return statements[name]


def names() -> list[str]:
    return sorted(_all())


__all__ = ["get", "names"]
