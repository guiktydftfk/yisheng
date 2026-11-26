#!/usr/bin/env python
"""SQLite 数据库备份与校验（Phase 1 备份/恢复方案的参考实现）。

为什么不能直接复制 .db 文件：
    Phase 1 使用 WAL 模式。已提交的事务可能还只在 ``yisheng.db-wal`` 里，
    主库文件尚未同步。**直接拷贝 ``yisheng.db`` 会漏数据**，甚至拷到
    "半张表"的状态。

    正确做法是让 SQLite 自己生成一致快照：
      * ``sqlite3.Connection.backup()``（本脚本采用，在线热备份，不阻塞读写）
      * 或 ``VACUUM INTO 'file'``（需要独占一点时间）

用法：
    # 备份到默认目录 backups/
    python scripts/db_backup.py

    # 指定输出文件
    python scripts/db_backup.py --out D:\\backups\\yisheng-2026-11-10.db

    # 校验一个已有备份（不写入任何东西）
    python scripts/db_backup.py --verify backups/yisheng-xxx.db

恢复步骤（必须停服务）：
    1. 停掉服务进程（否则恢复会被覆盖或加锁失败）
    2. 用备份文件替换 data/yisheng.db，并删除残留的 -wal / -shm
    3. 启动服务，用 GET /health?probe=write 与某条已知 UUID 验证
参见 docs/备份与恢复.md
"""

from __future__ import annotations

import argparse
import hashlib
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yisheng import config  # noqa: E402


def _open(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def fingerprint(db_path: Path) -> dict:
    """给数据库算一个"内容指纹"，用于比较源库与备份是否一致。

    两层校验：

    1. **结构指纹**（快）：条数、sequence 范围、以及把
       ``sequence|id|content_sha256`` 全部串起来再哈希。能发现丢行、多行、哈希变化。
    2. **内容重算**（慢但必要）：逐行用 ``content`` 重算 SHA-256，与存储的
       ``content_sha256`` 比对。能发现「内容被改、哈希保持原值」这种坏备份 ——
       这正是本函数早期版本的漏判（2026-11-23 修复，见
       ``docs/备份恢复演练报告-20261123.md`` §六）。

    为什么不能只靠第 1 层：早期实现只比对"存储的哈希"，于是手工改过 content
    而没改哈希的库会被判为"可用于恢复"。
    """
    started = time.perf_counter()
    conn = _open(db_path)
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS n, MIN(sequence) AS lo, MAX(sequence) AS hi FROM experiences"
        ).fetchone()
        digest = hashlib.sha256()
        mismatches: list[str] = []
        checked = 0
        for r in conn.execute(
            "SELECT sequence, id, content, content_sha256 FROM experiences ORDER BY sequence"
        ):
            digest.update(f"{r['sequence']}|{r['id']}|{r['content_sha256']}\n".encode())
            checked += 1
            actual = hashlib.sha256(r["content"].encode("utf-8")).hexdigest()
            if actual != r["content_sha256"]:
                mismatches.append(r["id"])
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
        schema_version = None
        has_version_table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version'"
        ).fetchone()
        if has_version_table:
            schema_version = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
        return {
            "count": int(row["n"]),
            "sequence_min": row["lo"],
            "sequence_max": row["hi"],
            "content_digest": digest.hexdigest(),
            "integrity_check": integrity,
            "journal_mode": journal,
            "schema_version": schema_version,
            "bytes": Path(db_path).stat().st_size,
            # 内容重算结果
            "content_checked": checked,
            "content_mismatches": mismatches,
            "content_verified": not mismatches,
            "content_check_seconds": round(time.perf_counter() - started, 3),
        }
    finally:
        conn.close()


def create_backup(src: Path, dst: Path) -> dict:
    """用 SQLite 在线备份 API 生成一致快照，并校验结果。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        raise FileExistsError(f"目标已存在，拒绝覆盖：{dst}")

    source = _open(src)
    target = sqlite3.connect(str(dst))
    try:
        source.backup(target)          # 官方热备份：复制一致快照，含 WAL 中已提交内容
    finally:
        target.close()
        source.close()

    src_fp = fingerprint(src)
    dst_fp = fingerprint(dst)

    ok = (
        src_fp["count"] == dst_fp["count"]
        and src_fp["content_digest"] == dst_fp["content_digest"]
        and dst_fp["integrity_check"] == "ok"
        # 内容重算：源库与备份都必须"每一行 content 与 content_sha256 对得上"。
        # 只比对存储的哈希不够 —— 那会漏掉"内容被改、哈希未改"的坏库。
        and src_fp["content_verified"]
        and dst_fp["content_verified"]
    )
    return {"source": src_fp, "backup": dst_fp, "verified": ok}


def _content_line(fp: dict) -> str:
    """内容重算结果的一行说明。"""
    if fp["content_verified"]:
        return f"{fp['content_checked']} 行全部一致（重算耗时 {fp['content_check_seconds']} s）"
    shown = ", ".join(fp["content_mismatches"][:3])
    more = f" 等 {len(fp['content_mismatches'])} 行" if len(fp["content_mismatches"]) > 3 else ""
    return f"❌ {len(fp['content_mismatches'])} 行 content 与 content_sha256 不一致：{shown}{more}"


def print_report(result: dict, dst: Path | None = None) -> None:
    src, bak = result["source"], result["backup"]
    print("=" * 66)
    print("备份结果")
    print("=" * 66)
    if dst is not None:
        print(f"  备份文件  : {dst}")
    print(f"  源库       : {src['count']} 条  sequence {src['sequence_min']}~{src['sequence_max']}"
          f"  {src['bytes']} 字节  journal={src['journal_mode']}")
    print(f"  备份库     : {bak['count']} 条  sequence {bak['sequence_min']}~{bak['sequence_max']}"
          f"  {bak['bytes']} 字节  journal={bak['journal_mode']}")
    print(f"  内容指纹   : {bak['content_digest'][:16]}…")
    print(f"  内容重算   : {_content_line(bak)}")
    print(f"  integrity  : {bak['integrity_check']}")
    print(f"  schema 版本: {bak['schema_version']}")
    ok_text = "✅ 通过（条数、内容指纹、内容重算、integrity 全部一致）"
    print(f"  一致性校验 : {ok_text if result['verified'] else '❌ 失败'}")


def main() -> int:
    parser = argparse.ArgumentParser(description="忆生 Phase 1 数据库备份/校验")
    parser.add_argument("--db", default=str(config.DB_PATH), help="源数据库路径")
    parser.add_argument("--out", default=None, help="备份输出路径")
    parser.add_argument("--verify", default=None, help="只校验已有备份文件，不创建新备份")
    args = parser.parse_args()

    if args.verify:
        target = Path(args.verify)
        if not target.exists():
            print(f"[失败] 文件不存在: {target}")
            return 2
        fp = fingerprint(target)
        print("=" * 66)
        print("备份文件校验")
        print("=" * 66)
        print(f"  路径       : {target}")
        print(f"  条数       : {fp['count']}  sequence {fp['sequence_min']}~{fp['sequence_max']}")
        print(f"  字节       : {fp['bytes']}")
        print(f"  integrity  : {fp['integrity_check']}")
        print(f"  schema 版本: {fp['schema_version']}")
        print(f"  内容指纹   : {fp['content_digest'][:16]}…")
        print(f"  内容重算   : {_content_line(fp)}")
        ok = fp["integrity_check"] == "ok" and fp["content_verified"]
        print(f"\n  {'✅ 可用于恢复' if ok else '❌ 备份已损坏或内容与哈希不一致，不可使用'}")
        return 0 if ok else 1

    src = Path(args.db)
    if not src.exists():
        print(f"[失败] 源数据库不存在: {src}")
        return 2

    if args.out:
        dst = Path(args.out)
    else:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        dst = ROOT / "backups" / f"yisheng-{stamp}.db"

    result = create_backup(src, dst)
    print_report(result, dst)
    if not result["verified"]:
        print("\n[失败] 备份与源库不一致，请勿使用该备份")
        return 1
    print("\n恢复步骤见 docs/备份与恢复.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
