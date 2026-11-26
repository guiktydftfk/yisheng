"""仓储层：**本包里唯一允许出现 SQL 的模块**。

设计约束（都来自 Phase 1 契约）：
  * 只有 insert / 只读查询 —— 不提供任何 UPDATE 或 DELETE 方法。
    结构上就不给「修改原始经历」留接口。
  * 列表查询一律 ``ORDER BY sequence DESC``，用键集游标翻页。
  * 所有值一律参数化绑定，绝不字符串拼接。
"""

from __future__ import annotations

import hashlib
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterable, Iterator

from .. import config

# 只读投影：列表与详情返回同一组字段（第 86 轮决定：列表返回完整 content，不做摘要）。
_PROJECTION = (
    "sequence, id, recorded_at, occurred_at, content, source, context, outcome, metadata, content_sha256"
)


def sha256_of(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def utc_now_str() -> str:
    return datetime.now(timezone.utc).strftime(config.UTC_FORMAT)


def new_experience_id() -> str:
    """契约 1：永久身份，UUID v4。"""
    return str(uuid.uuid4())


def insert_experience(
    conn: sqlite3.Connection,
    *,
    content: str,
    source: str | None = None,
    context: str | None = None,
    outcome: str | None = None,
    occurred_at: str | None = None,
    metadata: str | None = None,
) -> dict[str, Any]:
    """写入一条原始经历。

    ``recorded_at`` 由服务端在此处生成（契约 4），调用方无法提供。
    """
    experience_id = new_experience_id()
    recorded_at = utc_now_str()
    digest = sha256_of(content)

    cur = conn.execute(
        """
        INSERT INTO experiences
            (id, recorded_at, occurred_at, content, source, context, outcome, metadata, content_sha256)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (experience_id, recorded_at, occurred_at, content, source, context, outcome, metadata, digest),
    )
    return {
        "sequence": int(cur.lastrowid),
        "id": experience_id,
        "recorded_at": recorded_at,
        "occurred_at": occurred_at,
    }


def get_experience(conn: sqlite3.Connection, experience_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        f"SELECT {_PROJECTION} FROM experiences WHERE id = ?",
        (experience_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def list_experiences(
    conn: sqlite3.Connection,
    *,
    limit: int,
    before_sequence: int | None = None,
) -> list[dict[str, Any]]:
    """按 ``sequence DESC`` 取一页，多取 1 条用于判断 ``has_more``。

    ``before_sequence`` 即键集游标：只取序号严格小于它的记录。
    这就是为什么中途插入新记录不会导致翻页重复或遗漏 —— 新记录的 sequence 更大，
    永远落在已经翻过的区间里，不会挤进后续页。
    """
    if before_sequence is None:
        rows: Iterable[sqlite3.Row] = conn.execute(
            f"SELECT {_PROJECTION} FROM experiences ORDER BY sequence DESC LIMIT ?",
            (limit + 1,),
        )
    else:
        rows = conn.execute(
            f"SELECT {_PROJECTION} FROM experiences WHERE sequence < ? ORDER BY sequence DESC LIMIT ?",
            (before_sequence, limit + 1),
        )
    return [dict(r) for r in rows]


def count_experiences(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) AS n FROM experiences").fetchone()
    return int(row["n"])


def list_user_tables(conn: sqlite3.Connection) -> list[str]:
    """返回 ``main`` 库中的用户表名（排除 SQLite 内部表）。

    注意：必须用 ``sqlite_master`` —— ``PRAGMA table_list`` 会额外列出
    ``sqlite_schema`` 等内部表，不适合做「表集合恰好等于」的断言。
    """
    rows = conn.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [r["name"] for r in rows]


def list_non_table_objects(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """返回 ``main`` 库中的触发器 / 视图（Phase 1 必须为空）。

    用于契约测试：除了两张表，不允许存在任何隐藏的数据库对象。
    """
    rows = conn.execute(
        "SELECT type, name FROM sqlite_master "
        "WHERE type IN ('trigger', 'view') ORDER BY name"
    ).fetchall()
    return [(r["type"], r["name"]) for r in rows]


# ---------------------------------------------------------------------------
# Schema 版本（结构版本本身也走仓储层，保证「SQL 只出现在本文件」这条规则字面成立）
# ---------------------------------------------------------------------------

def schema_version_table_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
    ).fetchone()
    return row is not None


def read_schema_version(conn: sqlite3.Connection) -> int:
    """返回库中已应用的结构版本；无版本表或无记录时返回 0。"""
    if not schema_version_table_exists(conn):
        return 0
    row = conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
    return int(row["v"]) if row and row["v"] is not None else 0


def record_schema_version(conn: sqlite3.Connection, version: int) -> None:
    conn.execute(
        "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
        (int(version), utc_now_str()),
    )


# ---------------------------------------------------------------------------
# Phase 2：解释（append-only）
#
# 本段同样只允许 SELECT 与 INSERT —— 没有 UPDATE，也没有 DELETE。
# 「当前解释」靠 interpretation_heads 的最新一行推导，不靠改字段。
# ---------------------------------------------------------------------------

_INTERP_PROJECTION = (
    "sequence, id, experience_id, experience_sha256, content, content_sha256, "
    "generator_kind, generator_version, generator_params, generator_meta, recorded_at"
)


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """显式事务：写解释与写 head 必须在同一个事务里，要么都成，要么都不成。

    连接是 ``isolation_level=None``（自动提交），所以这里显式 BEGIN/COMMIT。
    用 ``BEGIN IMMEDIATE`` 提前拿写锁，避免读到旧值后再升级锁失败。
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        _safe_rollback(conn)
        raise
    else:
        conn.execute("COMMIT")


def _safe_rollback(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("ROLLBACK")
    except sqlite3.Error:  # pragma: no cover - 连接已坏时回滚也会失败
        pass


def new_interpretation_id() -> str:
    """解释的永久身份，UUID v4。"""
    return str(uuid.uuid4())


def insert_interpretation(
    conn: sqlite3.Connection,
    *,
    experience_id: str,
    experience_sha256: str,
    content: str,
    generator_kind: str,
    generator_version: str,
    generator_params: str,
    generator_meta: str = "{}",
) -> dict[str, Any]:
    """写入一条解释。写入即定稿，没有任何后续修改路径。

    ``recorded_at`` 由本层生成，调用方无法指定（与经历同一条规矩）。
    ``generator_meta`` 是**服务端**记录的溯源（模型/采样/输入区间），
    与调用方提供的 ``generator_params`` 分开存 —— 否则分不清"谁说的"。
    """
    interpretation_id = new_interpretation_id()
    recorded_at = utc_now_str()
    cur = conn.execute(
        """
        INSERT INTO interpretations
            (id, experience_id, experience_sha256, content, content_sha256,
             generator_kind, generator_version, generator_params, generator_meta, recorded_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            interpretation_id,
            experience_id,
            experience_sha256,
            content,
            sha256_of(content),
            generator_kind,
            generator_version,
            generator_params,
            generator_meta,
            recorded_at,
        ),
    )
    return {
        "id": interpretation_id,
        "sequence": int(cur.lastrowid),
        "experience_id": experience_id,
        "recorded_at": recorded_at,
    }


def set_interpretation_head(
    conn: sqlite3.Connection,
    *,
    experience_id: str,
    interpretation_id: str,
) -> None:
    """把某条经历当前的解释指向给定解释 —— **追加一行指针历史**，不改任何已有行。

    ``UNIQUE(interpretation_id)`` 保证同一条解释不会被指两次；
    若并发下真的撞上，唯一约束会抛 ``IntegrityError``，事务整体回滚。
    """
    conn.execute(
        "INSERT INTO interpretation_heads (experience_id, interpretation_id, set_at) "
        "VALUES (?, ?, ?)",
        (experience_id, interpretation_id, utc_now_str()),
    )


def get_interpretation(conn: sqlite3.Connection, interpretation_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        f"SELECT {_INTERP_PROJECTION} FROM interpretations WHERE id = ?",
        (interpretation_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def get_current_interpretation(
    conn: sqlite3.Connection, experience_id: str
) -> dict[str, Any] | None:
    """取某条经历**当前**的解释：head 历史里 sequence 最大的那条所指向的解释。"""
    row = conn.execute(
        f"""
        SELECT {", ".join("i." + c.strip() for c in _INTERP_PROJECTION.split(","))}
        FROM interpretation_heads AS h
        JOIN interpretations AS i ON i.id = h.interpretation_id
        WHERE h.experience_id = ?
        ORDER BY h.sequence DESC
        LIMIT 1
        """,
        (experience_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def list_head_history(conn: sqlite3.Connection, experience_id: str) -> list[dict[str, Any]]:
    """某条经历的 head 变更历史（按发生顺序）。用于推导 superseded_by。"""
    rows = conn.execute(
        "SELECT sequence, experience_id, interpretation_id, set_at "
        "FROM interpretation_heads WHERE experience_id = ? ORDER BY sequence ASC",
        (experience_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def list_interpretations_for_experience(
    conn: sqlite3.Connection,
    *,
    experience_id: str,
    limit: int,
    before_sequence: int | None = None,
) -> list[dict[str, Any]]:
    """按 ``sequence DESC`` 取某条经历的解释历史，多取 1 条判越界。"""
    if before_sequence is None:
        rows = conn.execute(
            f"SELECT {_INTERP_PROJECTION} FROM interpretations "
            "WHERE experience_id = ? ORDER BY sequence DESC LIMIT ?",
            (experience_id, limit + 1),
        )
    else:
        rows = conn.execute(
            f"SELECT {_INTERP_PROJECTION} FROM interpretations "
            "WHERE experience_id = ? AND sequence < ? ORDER BY sequence DESC LIMIT ?",
            (experience_id, before_sequence, limit + 1),
        )
    return [dict(r) for r in rows]


def count_interpretations(conn: sqlite3.Connection, experience_id: str | None = None) -> int:
    if experience_id is None:
        row = conn.execute("SELECT COUNT(*) AS n FROM interpretations").fetchone()
    else:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM interpretations WHERE experience_id = ?",
            (experience_id,),
        ).fetchone()
    return int(row["n"])


# ---------------------------------------------------------------------------
# 迁移与自检用的只读工具（v2 → v3 的"搬数据不丢"证明靠这些函数）
#
# 全部是 SELECT / PRAGMA，没有写入 —— 与仓储层"无 UPDATE/DELETE"的约束一致。
# ---------------------------------------------------------------------------

def database_file(conn: sqlite3.Connection) -> str | None:
    """返回主库文件路径（内存库返回空串，``:memory:`` 场景下为 None）。"""
    for row in conn.execute("PRAGMA database_list"):
        if row["name"] == "main":
            return row["file"] or None
    return None


def integrity_check(conn: sqlite3.Connection) -> str:
    return str(conn.execute("PRAGMA integrity_check").fetchone()[0])


def foreign_key_violations(conn: sqlite3.Connection) -> list[tuple[str, int, str, int]]:
    """返回 ``PRAGMA foreign_key_check`` 的违规行（空列表 = 无违规）。"""
    return [
        (r[0], int(r[1]), r[2] or "", int(r[3]))
        for r in conn.execute("PRAGMA foreign_key_check")
    ]


def digest_experiences(conn: sqlite3.Connection) -> str:
    """经历的逐行摘要（含 content 原文，比备份指纹更严）。"""
    h = hashlib.sha256()
    for r in conn.execute(
        "SELECT sequence, id, content, content_sha256, recorded_at FROM experiences ORDER BY sequence"
    ):
        h.update(f"{r['sequence']}|{r['id']}|{r['content']}|{r['content_sha256']}|{r['recorded_at']}\n".encode())
    return h.hexdigest()


def digest_interpretations(conn: sqlite3.Connection) -> str:
    """解释的逐行摘要（不含 generator_meta：v3 迁移会为新列填默认值）。"""
    h = hashlib.sha256()
    for r in conn.execute(
        "SELECT sequence, id, experience_id, content, content_sha256, generator_kind,"
        " generator_version, generator_params, recorded_at FROM interpretations ORDER BY sequence"
    ):
        h.update(
            f"{r['sequence']}|{r['id']}|{r['experience_id']}|{r['content']}|"
            f"{r['content_sha256']}|{r['generator_kind']}|{r['generator_version']}|"
            f"{r['generator_params']}|{r['recorded_at']}\n".encode()
        )
    return h.hexdigest()


def digest_heads(conn: sqlite3.Connection) -> str:
    """指针历史的逐行摘要。"""
    h = hashlib.sha256()
    for r in conn.execute(
        "SELECT sequence, experience_id, interpretation_id, set_at "
        "FROM interpretation_heads ORDER BY sequence"
    ):
        h.update(f"{r['sequence']}|{r['experience_id']}|{r['interpretation_id']}|{r['set_at']}\n".encode())
    return h.hexdigest()


def sequence_high_water(conn: sqlite3.Connection, table: str) -> int | None:
    """``sqlite_sequence`` 里某张表的高水位；没有记录时返回 None。

    用于证明"重建表之后序号不会复用"。
    """
    row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).fetchone()
    return int(row["seq"]) if row is not None else None


__all__ = [
    "count_experiences",
    "count_interpretations",
    "database_file",
    "digest_experiences",
    "digest_heads",
    "digest_interpretations",
    "foreign_key_violations",
    "get_current_interpretation",
    "get_experience",
    "get_interpretation",
    "insert_experience",
    "insert_interpretation",
    "integrity_check",
    "list_experiences",
    "list_head_history",
    "list_interpretations_for_experience",
    "list_non_table_objects",
    "list_user_tables",
    "new_experience_id",
    "new_interpretation_id",
    "read_schema_version",
    "record_schema_version",
    "schema_version_table_exists",
    "sequence_high_water",
    "set_interpretation_head",
    "sha256_of",
    "transaction",
    "utc_now_str",
]
