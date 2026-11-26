"""Schema 应用与版本迁移。

版本历史：
  * **1** — Phase 1：``schema_version`` + ``experiences``
  * **2** — Phase 2：新增 ``interpretations`` + ``interpretation_heads``
  * **3** — Phase 2B：``generator_kind`` 支持 ``llm``、新增 ``generator_meta``、
            ``interpretation_heads`` 增加"必须指向同一经历"的复合外键

**本文件不含任何内联 SQL。**
DDL 从 ``schema.sql`` 或 ``db/migrations/*.sql`` 读取并整体执行；版本表的读写、
迁移前后的数据摘要、外键自检全部委托给 :mod:`yisheng.db.repository`。
这样「SQL 只出现在 repository.py（以及纯 SQL 文件）」是可以被静态检查证明的事实。

迁移策略：

  * **v0 / v1 → v3**：``schema.sql`` 里每条 DDL 都是 ``IF NOT EXISTS``，
    且两张解释表本来就是目标形状，所以直接执行目标 schema 即可（可验证：见测试）。
  * **v2 → v3**：``CREATE TABLE IF NOT EXISTS`` **不会**修改已存在的表，
    因此必须重建表 —— 走 ``db/migrations/0003_interpretations_llm_and_fk.sql``。
  * 迁移前会把库复制成 ``<db>.pre-v3``：重建一旦提交就无法回退，备份是唯一的回滚路径。
  * 迁移后立刻做四件事的校验：integrity、外键、三张表逐行摘要、序号高水位。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .. import config
from . import repository

MIGRATIONS_DIR: Path = Path(__file__).resolve().parent / "migrations"
MIGRATION_0003: Path = MIGRATIONS_DIR / "0003_interpretations_llm_and_fk.sql"


def current_version(conn: sqlite3.Connection) -> int:
    """返回库中已应用的结构版本；空库返回 0。"""
    return repository.read_schema_version(conn)


def _apply_target_schema(conn: sqlite3.Connection) -> None:
    """执行目标版本的 schema（全部 IF NOT EXISTS，因此对空库/v1 库是纯增量）。"""
    conn.executescript(config.SCHEMA_SQL_PATH.read_text(encoding="utf-8"))


def _backup_before_rebuild(conn: sqlite3.Connection) -> Path | None:
    """把当前库复制成 ``<db>.pre-v3``（用 SQLite backup API，含 WAL 中已提交内容）。

    重建脚本一旦 COMMIT 就无法回退，所以这份副本是唯一的回滚手段。
    """
    db_file = repository.database_file(conn)
    if not db_file:  # 内存库：没有可复制的文件
        return None

    target = Path(str(db_file) + ".pre-v3")
    if target.exists():
        # 已经有一份更早的备份：不覆盖（那份对应"第一次升级前"的状态）
        return target

    dest = sqlite3.connect(str(target))
    try:
        conn.backup(dest)
    finally:
        dest.close()
    return target


def _migrate_v2_to_v3(conn: sqlite3.Connection) -> None:
    """v2 → v3：重建两张解释表（C1 枚举、C2 复合外键、C3 新列）。"""
    before_experiences = repository.digest_experiences(conn)
    before_interpretations = repository.digest_interpretations(conn)
    before_heads = repository.digest_heads(conn)
    before_counts = (repository.count_experiences(conn), repository.count_interpretations(conn))
    before_high_water = repository.sequence_high_water(conn, "interpretations")

    backup = _backup_before_rebuild(conn)

    conn.executescript(MIGRATION_0003.read_text(encoding="utf-8"))

    problems: list[str] = []

    integrity = repository.integrity_check(conn)
    if integrity != "ok":
        problems.append(f"integrity_check = {integrity}")

    violations = repository.foreign_key_violations(conn)
    if violations:
        problems.append(f"外键违规 {len(violations)} 行，首行={violations[0]}")

    if repository.digest_experiences(conn) != before_experiences:
        problems.append("experiences 逐行摘要发生变化")
    if repository.digest_interpretations(conn) != before_interpretations:
        problems.append("interpretations 逐行摘要发生变化")
    if repository.digest_heads(conn) != before_heads:
        problems.append("interpretation_heads 逐行摘要发生变化")
    if (repository.count_experiences(conn), repository.count_interpretations(conn)) != before_counts:
        problems.append("行数发生变化")

    after_high_water = repository.sequence_high_water(conn, "interpretations")
    if before_high_water is not None and (after_high_water or 0) < before_high_water:
        problems.append(
            f"序号高水位回退（{before_high_water} → {after_high_water}），可能复用旧序号"
        )

    if problems:
        hint = f"请用备份恢复：{backup}" if backup else "（内存库，无备份可恢复）"
        raise RuntimeError(
            "schema 2 → 3 迁移后的校验未通过：\n  - " + "\n  - ".join(problems) + f"\n{hint}"
        )

    repository.record_schema_version(conn, 3)


def apply_migrations(conn: sqlite3.Connection) -> int:
    """把库升级到 ``config.SCHEMA_VERSION``，返回应用后的版本。

    幂等：重复调用不会重复插入版本行，也不会重复重建表。
    """
    version = current_version(conn)
    if version > config.SCHEMA_VERSION:
        raise RuntimeError(
            f"数据库结构版本 {version} 高于代码期望的 {config.SCHEMA_VERSION}；"
            "本包不提供降级迁移。"
        )

    if version == config.SCHEMA_VERSION:
        return version

    if version in (0, 1):
        # 空库或只有 Phase 1 两张表：目标 schema 里两张解释表本来就是 v3 形状
        _apply_target_schema(conn)
        repository.record_schema_version(conn, config.SCHEMA_VERSION)
        return config.SCHEMA_VERSION

    # 只剩 version == 2 这一条路（当前版本上界是 3）
    _migrate_v2_to_v3(conn)
    return config.SCHEMA_VERSION


def init_db(db_path=None) -> int:
    """建库 + 应用迁移，返回结构版本。"""
    from .connection import connect

    conn = connect(db_path)
    try:
        return apply_migrations(conn)
    finally:
        conn.close()


__all__ = ["apply_migrations", "current_version", "init_db", "MIGRATION_0003", "MIGRATIONS_DIR"]
