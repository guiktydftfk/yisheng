#!/usr/bin/env python
"""可复现的性能基线脚本。

为什么要有这个：
    "写入约 300 条/秒" 这类数字如果只写在文档里，换台机器就无法核对。
    本脚本把**环境信息 + 测量方法 + 结果**一起打印出来，任何人跑同一条命令
    都能得到可比较的数字。

用法：
    python scripts/bench.py                 # 默认规模，输出 Markdown
    python scripts/bench.py --rows 2000     # 改规模
    python scripts/bench.py --json          # 机器可读

测量项：
    A. 单条提交写入（等价于 POST /observe 的写入路径，受 synchronous 影响）
    B. 单事务批量写入（导入场景）
    C. 键集分页全量遍历（limit=97）
    D. 单页最大负载（100 条 × 100,000 字符）的列表查询耗时与响应大小

注意：结果强依赖磁盘与 CPU。请把本脚本打印的环境信息一起记录。
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yisheng import config  # noqa: E402
from yisheng.db import repository  # noqa: E402
from yisheng.db.connection import connect  # noqa: E402
from yisheng.db.migrate import apply_migrations  # noqa: E402
from yisheng.services import experience_service  # noqa: E402


def env_info() -> dict:
    import sqlite3

    return {
        "python": platform.python_version(),
        "python_executable": sys.executable,
        "python_impl": platform.python_implementation(),
        "sqlite": sqlite3.sqlite_version,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor() or "(未知)",
        "cpu_count": os_cpu_count(),
        "sync_mode": config.SYNCHRONOUS_MODE,
        "journal_mode": "WAL",
        "busy_timeout_ms": config.SQLITE_BUSY_TIMEOUT_MS,
        "content_max_chars": config.MAX_CONTENT_CHARS,
        "metadata_max_chars": config.MAX_METADATA_CHARS,
    }


def os_cpu_count() -> int | None:
    import os

    return os.cpu_count()


def prepare_db(work: Path) -> Path:
    work.mkdir(parents=True, exist_ok=True)
    db = work / "bench.db"
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db) + suffix)
        if p.exists():
            p.unlink()
    conn = connect(db)
    try:
        apply_migrations(conn)
    finally:
        conn.close()
    return db


def bench_single_commit(db: Path, rows: int) -> dict:
    conn = connect(db)
    try:
        t0 = time.perf_counter()
        for i in range(rows):
            repository.insert_experience(conn, content=f"单条提交 #{i}", source="bench")
        dt = time.perf_counter() - t0
    finally:
        conn.close()
    return {
        "rows": rows,
        "seconds": round(dt, 4),
        "rows_per_sec": round(rows / dt, 1),
        "ms_per_row": round(dt / rows * 1000, 3),
    }


def bench_batch(db: Path, rows: int, batch: int = 1000) -> dict:
    conn = connect(db)
    try:
        t0 = time.perf_counter()
        done = 0
        while done < rows:
            n = min(batch, rows - done)
            conn.execute("BEGIN IMMEDIATE")
            for i in range(n):
                repository.insert_experience(conn, content=f"批量 #{done + i}", source="bench")
            conn.execute("COMMIT")
            done += n
        dt = time.perf_counter() - t0
    finally:
        conn.close()
    return {
        "rows": rows,
        "batch_size": batch,
        "seconds": round(dt, 4),
        "rows_per_sec": round(rows / dt, 1),
    }


def bench_pagination(db: Path, limit: int = 97) -> dict:
    conn = connect(db)
    try:
        seen: list[int] = []
        latencies: list[float] = []
        cursor = None
        pages = 0
        t0 = time.perf_counter()
        while True:
            tp = time.perf_counter()
            page = experience_service.list_experiences(conn, limit=limit, cursor=cursor)
            latencies.append((time.perf_counter() - tp) * 1000)
            seen.extend(x["sequence"] for x in page["items"])
            pages += 1
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
            if pages > 100_000:
                raise RuntimeError("翻页未终止")
        total = time.perf_counter() - t0
    finally:
        conn.close()
    return {
        "page_limit": limit,
        "pages": pages,
        "rows_traversed": len(seen),
        "total_seconds": round(total, 4),
        "page_ms_median": round(statistics.median(latencies), 3),
        "page_ms_max": round(max(latencies), 3),
        "no_dup": len(seen) == len(set(seen)),
        "desc": seen == sorted(seen, reverse=True),
    }


def bench_max_page_payload() -> dict:
    """100 条 × 100,000 字符记录的列表查询（摘要形态）。"""
    work = ROOT / ".bench_tmp"
    db = prepare_db(work)
    big = "忆" * config.MAX_CONTENT_CHARS
    conn = connect(db)
    try:
        for _ in range(config.MAX_PAGE_LIMIT):
            repository.insert_experience(conn, content=big)

        t0 = time.perf_counter()
        page = experience_service.list_experiences(conn, limit=config.MAX_PAGE_LIMIT)
        ms = (time.perf_counter() - t0) * 1000
        payload = len(json.dumps(page, ensure_ascii=False).encode("utf-8"))
    finally:
        conn.close()
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(db) + suffix)
            if p.exists():
                p.unlink()
        try:
            work.rmdir()
        except OSError:
            pass
    return {
        "items": len(page["items"]),
        "content_chars_total": sum(x["content_length"] for x in page["items"]),
        "ms": round(ms, 1),
        "response_bytes": payload,
        "has_full_content": any("content" in x for x in page["items"]),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="忆生 Phase 1 性能基线")
    parser.add_argument("--rows", type=int, default=500, help="单条提交测试行数（默认 500）")
    parser.add_argument("--batch-rows", type=int, default=20_000, help="批量写入行数（默认 20000）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()

    work = ROOT / ".bench_tmp"
    env = env_info()

    db = prepare_db(work)
    single = bench_single_commit(db, args.rows)
    db2 = prepare_db(work)  # 干净库测批量
    batch = bench_batch(db2, args.batch_rows)
    db3 = prepare_db(work)
    bench_batch(db3, args.batch_rows, batch=5000)   # 造数据用于分页
    pagination = bench_pagination(db3)
    payload = bench_max_page_payload()

    result = {"env": env, "single_commit_write": single, "batch_write": batch,
              "pagination": pagination, "max_page_payload": payload}

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    print("## 环境")
    print()
    print("| 项 | 值 |")
    print("|---|---|")
    for k, v in env.items():
        print(f"| `{k}` | {v} |")
    print()
    print("## A. 单条提交写入（等价 POST /observe 写入路径）")
    print()
    print(f"- {single['rows']} 条，耗时 {single['seconds']} s")
    print(f"- **{single['rows_per_sec']} 条/秒**，即 **{single['ms_per_row']} ms/条**")
    print()
    print("## B. 单事务批量写入（导入场景）")
    print()
    print(f"- {batch['rows']} 条，batch={batch['batch_size']}，耗时 {batch['seconds']} s")
    print(f"- **{batch['rows_per_sec']} 条/秒**")
    print()
    print("## C. 键集分页全量遍历")
    print()
    print(f"- limit={pagination['page_limit']}，{pagination['pages']} 页")
    print(f"- 遍历 {pagination['rows_traversed']} 条，总耗时 {pagination['total_seconds']} s")
    print(f"- 单页延迟：中位 {pagination['page_ms_median']} ms，最大 {pagination['page_ms_max']} ms")
    print(f"- 无重复：{pagination['no_dup']}　严格降序：{pagination['desc']}")
    print()
    print("## D. 单页最大负载（100 条 × 100,000 字符）")
    print()
    print(f"- 列表查询 {payload['ms']} ms")
    print(f"- 覆盖 content 共 {payload['content_chars_total']:,} 字符")
    print(f"- 响应体 **{payload['response_bytes']:,} 字节**（约 {payload['response_bytes']/1024:.1f} KB）")
    print(f"- 摘要中是否含 content 全文：{payload['has_full_content']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
