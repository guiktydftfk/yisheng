"""P1-4：数据库备份与恢复方案（实现层面的测试）。

验证重点：
  * 用 SQLite 官方 backup API 生成的快照与源库**完全一致**（条数 + 内容指纹）；
  * 备份能捕获 **WAL 中尚未合并的已提交事务**（这正是"直接拷 .db 文件"会漏的）；
  * 备份文件通过 integrity_check，且能独立读取（可恢复）。

不测：真实断电/磁盘故障下的备份行为（无法在测试中模拟）。
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import db_backup  # noqa: E402

from yisheng import config  # noqa: E402
from yisheng.db import repository  # noqa: E402
from yisheng.db.connection import connect  # noqa: E402
from yisheng.db.migrate import init_db  # noqa: E402


@pytest.mark.sqlite
def test_backup_matches_source(workdir):
    """备份与源库的条数、内容指纹、integrity 必须完全一致。"""
    db = workdir / "src.db"
    init_db(db)
    conn = connect(db)
    try:
        for i in range(25):
            repository.insert_experience(conn, content=f"经历 #{i}", source="backup-test")
    finally:
        conn.close()

    result = db_backup.create_backup(db, workdir / "bak.db")

    assert result["verified"] is True
    assert result["backup"]["count"] == 25
    assert result["backup"]["content_digest"] == result["source"]["content_digest"]
    assert result["backup"]["integrity_check"] == "ok"
    assert result["backup"]["schema_version"] == config.SCHEMA_VERSION


@pytest.mark.sqlite
def test_backup_includes_committed_wal_data(workdir):
    """关键点：在 WAL 尚未 checkpoint 时备份，也不能漏掉已提交事务。

    这正是不该直接复制 .db 文件的原因。
    """
    db = workdir / "wal.db"
    init_db(db)

    writer = connect(db)
    try:
        for i in range(10):
            repository.insert_experience(writer, content=f"WAL 中的经历 {i}")

        # 此时数据很可能还在 -wal 里；主库文件大小可能还没变
        wal = Path(str(db) + "-wal")
        assert wal.exists(), "WAL 文件应存在"

        result = db_backup.create_backup(db, workdir / "bak-wal.db")
        assert result["backup"]["count"] == 10, "备份漏掉了 WAL 中已提交的数据"
        assert result["verified"] is True
    finally:
        writer.close()


@pytest.mark.sqlite
def test_backup_is_readable_and_independent(workdir):
    """备份是独立可读的数据库：断开源库后仍能正常查询。"""
    db = workdir / "a.db"
    init_db(db)
    conn = connect(db)
    try:
        created = repository.insert_experience(conn, content="备份后源库会被关掉")
    finally:
        conn.close()

    bak = workdir / "b.db"
    db_backup.create_backup(db, bak)

    # 源库删除后，备份仍可独立打开并读出同一条记录
    db.unlink()
    for suffix in ("-wal", "-shm"):
        p = Path(str(db) + suffix)
        if p.exists():
            p.unlink()

    restored = connect(bak)
    try:
        row = repository.get_experience(restored, created["id"])
        assert row is not None
        assert row["content"] == "备份后源库会被关掉"
        assert row["sequence"] == created["sequence"]
    finally:
        restored.close()


@pytest.mark.sqlite
def test_restore_roundtrip_replaces_database(workdir):
    """模拟恢复：用备份替换现行库，数据回到备份时刻的状态。"""
    db = workdir / "live.db"
    init_db(db)

    conn = connect(db)
    try:
        keep = repository.insert_experience(conn, content="备份时刻已存在")
    finally:
        conn.close()

    bak = workdir / "snapshot.db"
    db_backup.create_backup(db, bak)

    # 备份之后又写入两条（恢复后应当消失）
    conn = connect(db)
    try:
        repository.insert_experience(conn, content="备份之后才写的 1")
        repository.insert_experience(conn, content="备份之后才写的 2")
        assert repository.count_experiences(conn) == 3
    finally:
        conn.close()

    # 恢复：删掉现行库与 WAL 旁路文件，用备份顶上
    for path in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
        if path.exists():
            path.unlink()
    bak.replace(db)

    restored = connect(db)
    try:
        assert repository.count_experiences(restored) == 1
        assert repository.get_experience(restored, keep["id"]) is not None
        assert restored.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        restored.close()


@pytest.mark.sqlite
def test_backup_refuses_to_overwrite(workdir):
    """不允许静默覆盖已有备份文件。"""
    db = workdir / "x.db"
    init_db(db)
    existing = workdir / "already.db"
    existing.write_text("占位", encoding="utf-8")

    with pytest.raises(FileExistsError):
        db_backup.create_backup(db, existing)


@pytest.mark.sqlite
def test_fingerprint_detects_single_row_change(workdir):
    """指纹必须能发现"只差一行/一个哈希"的变化。"""
    db = workdir / "f.db"
    init_db(db)
    conn = connect(db)
    try:
        for i in range(5):
            repository.insert_experience(conn, content=f"e{i}")
    finally:
        conn.close()

    before = db_backup.fingerprint(db)

    # 直接篡改一行的 content_sha256（模拟损坏），指纹必须变化
    raw = sqlite3.connect(str(db))
    raw.execute("UPDATE experiences SET content_sha256 = 'deadbeef' WHERE sequence = 3")
    raw.commit()
    raw.close()

    after = db_backup.fingerprint(db)
    assert before["content_digest"] != after["content_digest"]
    assert before["count"] == after["count"]      # 条数没变，靠指纹才能发现


# ---------------------------------------------------------------------------
# 回归：2026-11-23 修复的漏判 —— "内容被改、哈希保持原值"
#
# 旧实现只比对**存储的** content_sha256，因此这种库会被判为"✅ 可用于恢复"。
# 新实现逐行重算 content 的 SHA-256，必须能发现。
# ---------------------------------------------------------------------------

@pytest.mark.sqlite
def test_fingerprint_recomputes_content_and_detects_stale_hash(workdir):
    db = workdir / "stale.db"
    init_db(db)
    conn = connect(db)
    try:
        for i in range(3):
            repository.insert_experience(conn, content=f"原始内容 #{i}")
    finally:
        conn.close()

    assert db_backup.fingerprint(db)["content_verified"] is True

    # 只改 content，content_sha256 保持原值（这正是旧实现漏掉的形态）
    raw = sqlite3.connect(str(db))
    victim = raw.execute("SELECT id FROM experiences WHERE sequence = 2").fetchone()[0]
    raw.execute("UPDATE experiences SET content = '内容被换掉了' WHERE id = ?", (victim,))
    raw.commit()
    raw.close()

    fp = db_backup.fingerprint(db)
    assert fp["content_verified"] is False
    assert fp["content_mismatches"] == [victim]
    # 结构指纹不变 —— 证明只靠 content_digest 确实发现不了
    assert fp["count"] == 3


@pytest.mark.sqlite
def test_create_backup_refuses_tampered_source(workdir):
    """源库有"内容与哈希不一致"的行时，备份不能被判为可用于恢复。"""
    db = workdir / "tampered.db"
    init_db(db)
    conn = connect(db)
    try:
        repository.insert_experience(conn, content="完好")
    finally:
        conn.close()

    raw = sqlite3.connect(str(db))
    raw.execute("UPDATE experiences SET content = '偷偷改掉' WHERE sequence = 1")
    raw.commit()
    raw.close()

    result = db_backup.create_backup(db, workdir / "bak.db")
    assert result["verified"] is False
    assert result["source"]["content_verified"] is False
    assert result["backup"]["content_verified"] is False


@pytest.mark.sqlite
def test_verify_cli_fails_on_tampered_backup(workdir, monkeypatch, capsys):
    """--verify 对坏备份必须返回非 0，且打印 ❌（不能再说"可用于恢复"）。"""
    db = workdir / "cli.db"
    init_db(db)
    conn = connect(db)
    try:
        for i in range(4):
            repository.insert_experience(conn, content=f"cli {i}")
    finally:
        conn.close()

    bak = workdir / "cli-bak.db"
    assert db_backup.create_backup(db, bak)["verified"] is True

    raw = sqlite3.connect(str(bak))
    raw.execute("UPDATE experiences SET content = '备份里的内容被改' WHERE sequence = 2")
    raw.commit()
    raw.close()

    monkeypatch.setattr(sys, "argv", ["db_backup.py", "--verify", str(bak)])
    rc = db_backup.main()
    out = capsys.readouterr().out
    assert rc == 1
    assert "不可使用" in out
    assert "可用于恢复" not in out


@pytest.mark.sqlite
def test_verify_cli_passes_clean_backup(workdir, monkeypatch, capsys):
    """正常备份仍然必须判为可用（防止修复把好备份也判坏）。"""
    db = workdir / "ok.db"
    init_db(db)
    conn = connect(db)
    try:
        for i in range(4):
            repository.insert_experience(conn, content=f"ok {i}")
    finally:
        conn.close()

    bak = workdir / "ok-bak.db"
    assert db_backup.create_backup(db, bak)["verified"] is True

    monkeypatch.setattr(sys, "argv", ["db_backup.py", "--verify", str(bak)])
    assert db_backup.main() == 0
    assert "可用于恢复" in capsys.readouterr().out
