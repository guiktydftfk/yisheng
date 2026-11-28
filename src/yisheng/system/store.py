"""系统库：任务队列、元记忆事件、策略、快照（Walking Skeleton）。

**为什么独立于 ``yisheng.db``**：主库的表集合被冻结测试写死（恰好 4 张表，且不允许视图）。
把新表放进主库会直接破坏 Phase 1/2 的冻结契约；放在独立文件里则是纯新增，
删掉 ``system.db`` 即可整体回滚。

主库依旧是唯一的事实来源（经历 + 解释），本文件只存"系统自己的运行状态"。
DDL 与语句分别放在 ``schema.sql`` / ``queries.sql``：契约要求 SQL 只出现在
``repository.py``，而 ``repository.py`` 又不允许 UPDATE/DELETE。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .. import config

_SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def utc_after(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="seconds")


def default_path() -> Path:
    """系统库默认路径：跟随 ``config.DATA_DIR``（测试会 monkeypatch 它）。"""
    return Path(config.DATA_DIR) / config.SYSTEM_DB_FILENAME


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    """打开系统库（不存在则创建并初始化）。"""
    db_path = Path(path) if path is not None else default_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.executescript(_SCHEMA_PATH.read_text(encoding="utf-8"))
    return conn


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def loads(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:  # pragma: no cover - 防御
        return default


__all__ = ["connect", "default_path", "dumps", "loads", "utc_after", "utc_now"]
