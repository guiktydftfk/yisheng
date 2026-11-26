"""迁移测试：v1 → v3、v2 → v3。

两个关键命题：
  * **v1 可以一步建到 v3**（两张解释表本来就是目标形状）；
  * **v2 必须重建表**（`CREATE TABLE IF NOT EXISTS` 不会修改已存在的表），
    且重建后**所有既有数据逐行不变**，新约束真的生效。
"""

from __future__ import annotations

import sqlite3

import pytest

from yisheng import config
from yisheng.db import repository
from yisheng.db.connection import connect
from yisheng.db.migrate import apply_migrations

# Phase 1（v1）的原始 DDL
V1_DDL = """
CREATE TABLE IF NOT EXISTS experiences (
    sequence       INTEGER PRIMARY KEY AUTOINCREMENT,
    id             TEXT    NOT NULL UNIQUE,
    recorded_at    TEXT    NOT NULL,
    occurred_at    TEXT,
    content        TEXT    NOT NULL,
    source         TEXT,
    context        TEXT,
    outcome        TEXT,
    metadata       TEXT,
    content_sha256 TEXT    NOT NULL,
    CHECK (length(content) > 0),
    CHECK (recorded_at IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_exp_sequence_desc ON experiences (sequence DESC);
CREATE INDEX IF NOT EXISTS idx_exp_recorded_at   ON experiences (recorded_at);
CREATE TABLE IF NOT EXISTS schema_version (
    version    INTEGER NOT NULL PRIMARY KEY,
    applied_at TEXT    NOT NULL
);
"""

# Phase 2A（v2）的原始 DDL —— 与 2026-11-20 时的 schema 一致，**不要跟着 schema.sql 改**
V2_DDL = """
CREATE TABLE IF NOT EXISTS interpretations (
    sequence          INTEGER PRIMARY KEY AUTOINCREMENT,
    id                TEXT    NOT NULL UNIQUE,
    experience_id     TEXT    NOT NULL REFERENCES experiences(id),
    experience_sha256 TEXT    NOT NULL,
    content           TEXT    NOT NULL,
    content_sha256    TEXT    NOT NULL,
    generator_kind    TEXT    NOT NULL,
    generator_version TEXT    NOT NULL,
    generator_params  TEXT    NOT NULL,
    recorded_at       TEXT    NOT NULL,
    CHECK (length(content) > 0),
    CHECK (generator_kind IN ('rule', 'manual'))
);
CREATE INDEX IF NOT EXISTS idx_interp_sequence_desc ON interpretations (sequence DESC);
CREATE INDEX IF NOT EXISTS idx_interp_experience     ON interpretations (experience_id, sequence DESC);
CREATE TABLE IF NOT EXISTS interpretation_heads (
    sequence          INTEGER PRIMARY KEY AUTOINCREMENT,
    experience_id     TEXT    NOT NULL REFERENCES experiences(id),
    interpretation_id TEXT    NOT NULL UNIQUE REFERENCES interpretations(id),
    set_at            TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_head_experience ON interpretation_heads (experience_id, sequence DESC);
"""


def _seed_experiences(conn: sqlite3.Connection, n: int = 2) -> None:
    for i in range(n):
        repository.insert_experience(conn, content=f"v1 里的经历 #{i}")


def _seed_v2_interpretations(conn: sqlite3.Connection, experience_ids: list[str]) -> list[str]:
    """按 v2 的列直接写解释与 head（不能用 repository：那里已经会写 generator_meta）。"""
    created: list[str] = []
    for idx, exp_id in enumerate(experience_ids):
        for version in range(2):
            iid = f"11111111-0000-4000-8000-{idx:04d}{version:08d}"[:36]
            content = f"v2 的解释 #{idx}-{version}"
            conn.execute(
                "INSERT INTO interpretations (id, experience_id, experience_sha256, content,"
                " content_sha256, generator_kind, generator_version, generator_params, recorded_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    iid,
                    exp_id,
                    repository.sha256_of(f"v1 里的经历 #{idx}"),
                    content,
                    repository.sha256_of(content),
                    "rule" if version == 0 else "manual",
                    "rule-1" if version == 0 else "manual",
                    "{}",
                    repository.utc_now_str(),
                ),
            )
            conn.execute(
                "INSERT INTO interpretation_heads (experience_id, interpretation_id, set_at)"
                " VALUES (?, ?, ?)",
                (exp_id, iid, repository.utc_now_str()),
            )
            created.append(iid)
    return created


@pytest.fixture()
def v1_db(workdir):
    path = workdir / "v1.db"
    conn = connect(path)
    conn.executescript(V1_DDL)
    conn.execute(
        "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
        (1, "2026-11-07T00:00:00.000000+00:00"),
    )
    _seed_experiences(conn)
    yield conn, path
    conn.close()


@pytest.fixture()
def v2_db(workdir):
    path = workdir / "v2.db"
    conn = connect(path)
    conn.executescript(V1_DDL)
    conn.executescript(V2_DDL)
    conn.execute(
        "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
        (2, "2026-11-20T00:00:00.000000+00:00"),
    )
    _seed_experiences(conn)
    exp_ids = [r["id"] for r in conn.execute("SELECT id FROM experiences ORDER BY sequence")]
    _seed_v2_interpretations(conn, exp_ids)
    yield conn, path
    conn.close()


# ---------------------------------------------------------------- v1 起点

def test_v1_database_starts_with_two_tables(v1_db):
    conn, _ = v1_db
    assert set(repository.list_user_tables(conn)) == {"experiences", "schema_version"}
    assert repository.read_schema_version(conn) == 1


def test_v1_upgrades_straight_to_v3(v1_db):
    """v1 一步到 v3：两张解释表本来就按目标形状创建，不需要重建。"""
    conn, _ = v1_db
    before = repository.digest_experiences(conn)

    assert apply_migrations(conn) == config.SCHEMA_VERSION == 3
    assert repository.read_schema_version(conn) == 3
    assert repository.digest_experiences(conn) == before
    assert set(repository.list_user_tables(conn)) == {
        "experiences", "schema_version", "interpretations", "interpretation_heads",
    }
    # 版本历史：v1 → v3 直接记录目标版本（不伪造中间的 2）
    versions = [r["version"] for r in conn.execute("SELECT version FROM schema_version ORDER BY version")]
    assert versions == [1, 3]


# ---------------------------------------------------------------- v2 起点

def test_v2_database_starts_with_four_tables(v2_db):
    conn, _ = v2_db
    assert set(repository.list_user_tables(conn)) == {
        "experiences", "schema_version", "interpretations", "interpretation_heads",
    }
    assert repository.count_interpretations(conn) == 4
    assert repository.read_schema_version(conn) == 2


def test_v2_to_v3_preserves_every_row(v2_db):
    """重建两张表之后，三张表的数据必须逐行一致（这是迁移的核心命题）。"""
    conn, _ = v2_db
    before = {
        "experiences": repository.digest_experiences(conn),
        "interpretations": repository.digest_interpretations(conn),
        "heads": repository.digest_heads(conn),
        "interp_count": repository.count_interpretations(conn),
        "exp_count": repository.count_experiences(conn),
    }

    assert apply_migrations(conn) == 3

    assert repository.digest_experiences(conn) == before["experiences"]
    assert repository.digest_interpretations(conn) == before["interpretations"]
    assert repository.digest_heads(conn) == before["heads"]
    assert repository.count_interpretations(conn) == before["interp_count"]
    assert repository.count_experiences(conn) == before["exp_count"]
    assert repository.integrity_check(conn) == "ok"
    assert repository.foreign_key_violations(conn) == []


def test_v2_to_v3_backfills_generator_meta(v2_db):
    conn, _ = v2_db
    apply_migrations(conn)
    metas = {r["generator_meta"] for r in conn.execute("SELECT generator_meta FROM interpretations")}
    assert metas == {"{}"}


def test_v2_to_v3_allows_llm_kind(v2_db):
    """C1：重建后 CHECK 真的接受 'llm'（不是只改了代码常量）。"""
    conn, _ = v2_db
    apply_migrations(conn)
    exp_id = conn.execute("SELECT id FROM experiences ORDER BY sequence LIMIT 1").fetchone()["id"]
    with repository.transaction(conn):
        created = repository.insert_interpretation(
            conn,
            experience_id=exp_id,
            experience_sha256=repository.sha256_of("v1 里的经历 #0"),
            content="llm 产出（测试用）",
            generator_kind="llm",
            generator_version="llm-test/p1",
            generator_params="{}",
            generator_meta='{"engine":"test"}',
        )
        repository.set_interpretation_head(
            conn, experience_id=exp_id, interpretation_id=created["id"]
        )
    row = repository.get_interpretation(conn, created["id"])
    assert row is not None and row["generator_kind"] == "llm"
    assert row["generator_meta"] == '{"engine":"test"}'


def test_v2_to_v3_enforces_cross_experience_head(v2_db):
    """C2：重建后，"head 指向别的经历的解释"在**数据库层**被拒绝。"""
    conn, _ = v2_db
    apply_migrations(conn)
    ids = [r["id"] for r in conn.execute("SELECT id FROM experiences ORDER BY sequence")]
    a, b = ids[0], ids[1]

    # 造一条属于 B、没有 head 的解释
    orphan = repository.new_interpretation_id()
    conn.execute(
        "INSERT INTO interpretations (id, experience_id, experience_sha256, content, content_sha256,"
        " generator_kind, generator_version, generator_params, recorded_at)"
        " VALUES (?, ?, ?, ?, ?, 'manual', 'manual', '{}', ?)",
        (
            orphan,
            b,
            repository.sha256_of("v1 里的经历 #1"),
            "属于 B 的解释",
            repository.sha256_of("属于 B 的解释"),
            repository.utc_now_str(),
        ),
    )

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO interpretation_heads (experience_id, interpretation_id, set_at)"
            " VALUES (?, ?, ?)",
            (a, orphan, repository.utc_now_str()),
        )


def test_v2_to_v3_does_not_reuse_sequence(v2_db):
    """重建表之后不能复用旧序号（sqlite_sequence 的高水位必须保住）。"""
    conn, _ = v2_db
    before = repository.sequence_high_water(conn, "interpretations")
    assert before is not None

    apply_migrations(conn)

    after = repository.sequence_high_water(conn, "interpretations")
    assert after is not None and after >= before

    exp_id = conn.execute("SELECT id FROM experiences ORDER BY sequence LIMIT 1").fetchone()["id"]
    with repository.transaction(conn):
        created = repository.insert_interpretation(
            conn,
            experience_id=exp_id,
            experience_sha256=repository.sha256_of("v1 里的经历 #0"),
            content="迁移后新写的一条",
            generator_kind="manual",
            generator_version="manual",
            generator_params="{}",
        )
        repository.set_interpretation_head(conn, experience_id=exp_id, interpretation_id=created["id"])
    assert created["sequence"] > before


def test_v2_to_v3_writes_a_pre_migration_backup(v2_db):
    """重建前必须留一份 <db>.pre-v3（唯一回滚路径）。"""
    conn, path = v2_db
    backup = path.with_name(path.name + ".pre-v3")
    assert not backup.exists()
    apply_migrations(conn)
    assert backup.exists() and backup.stat().st_size > 0


# ---------------------------------------------------------------- 幂等与降级

def test_upgrade_is_idempotent(v2_db):
    conn, _ = v2_db
    apply_migrations(conn)
    apply_migrations(conn)
    versions = [r["version"] for r in conn.execute("SELECT version FROM schema_version ORDER BY version")]
    assert versions == [2, 3]
    assert repository.read_schema_version(conn) == 3


def test_refuse_downgrade(v1_db):
    conn, _ = v1_db
    conn.execute(
        "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
        (99, "2099-01-01T00:00:00.000000+00:00"),
    )
    with pytest.raises(RuntimeError, match="不提供降级迁移"):
        apply_migrations(conn)
