"""后台 worker（Walking Skeleton）。

用法::

    python -m yisheng.worker --once          # 处理当前队列后退出
    python -m yisheng.worker --once --limit 10
    python -m yisheng.worker --backfill      # 把所有没有解释的经历排进队列

设计：**串行单写者**。本地只有一个 GPU 与一个 SQLite 写锁，并发只会互相拖死。
崩溃安全靠租约：进程被杀后，``lease_until`` 过期，任务自动回到队列。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from typing import Any

from . import config
from .db import repository
from .db.connection import connect
from .services import interpretation_service, reextract
from .system import events, queue, sql, store

logger = logging.getLogger("yisheng.worker")


def _server_meta(experience: dict[str, Any]) -> dict[str, Any]:
    """worker 产出的解释必须带 input_range，否则覆盖率无法计算。"""
    return {
        "input_mode": "full",
        "input_range": [0, len(experience["content"])],
        "source": "worker",
        "policy_id": "pol-skeleton",
        "prompt_version": config.LLM_PROMPT_VERSION,
    }


def enqueue_pending(conn, sysconn) -> int:
    """把"没有当前解释"的经历排进队列，返回新入队条数。"""
    rows = conn.execute(sql.get("pending.experiences")).fetchall()
    created = 0
    for row in rows:
        _, is_new = queue.enqueue(sysconn, kind="interpret", target_id=row["id"])
        created += int(is_new)
    return created


def run_once(
    *,
    limit: int | None = None,
    generator_kind: str | None = None,
    main_db: str | None = None,
    system_db: str | None = None,
) -> dict[str, Any]:
    """处理一批任务，返回统计。"""
    kind = generator_kind or config.WORKER_GENERATOR_KIND
    sysconn = store.connect(system_db)
    conn = connect(main_db) if main_db else connect()
    processed = failed = 0
    try:
        reclaimed = queue.reclaim_expired(sysconn)
        while limit is None or processed + failed < limit:
            task = queue.lease_next(sysconn)
            if task is None:
                break
            try:
                if task["kind"] not in ("interpret", "reextract"):
                    raise ValueError(f"未知任务类型: {task['kind']}")
                experience = repository.get_experience(conn, task["target_id"])
                if experience is None:
                    raise LookupError(f"经历不存在: {task['target_id']}")

                payload = store.loads(task.get("payload"), {}) or {}
                manual_content = payload.get("content") if isinstance(payload, dict) else None
                use_kind = "manual" if manual_content else kind

                if task["kind"] == "reextract":
                    span = payload.get("span") if isinstance(payload, dict) else None
                    if not (isinstance(span, list) and len(span) == 2):
                        raise ValueError(f"reextract 任务缺少 span: {payload}")
                    window = (int(span[0]), int(span[1]))
                    created = interpretation_service.create_interpretation(
                        conn,
                        experience_id=experience["id"],
                        generator_kind="llm",
                        generator_params=config.WORKER_GENERATOR_PARAMS,
                        window=window,
                    )
                else:
                    created = interpretation_service.create_interpretation(
                        conn,
                        experience_id=experience["id"],
                        generator_kind=use_kind,
                        content=manual_content,
                        generator_params=config.WORKER_GENERATOR_PARAMS,
                        server_meta=_server_meta(experience),
                    )
                queue.complete(sysconn, task["id"])
                events.emit(
                    sysconn,
                    actor="worker",
                    action="interpret.done",
                    target_kind="experience",
                    target_id=experience["id"],
                    outcome="ok",
                    detail={"task_id": task["id"], "interpretation_id": created["id"]},
                    prompt_version=config.LLM_PROMPT_VERSION,
                )
                processed += 1
            except Exception as exc:  # noqa: BLE001 - worker 必须吞掉单任务异常
                status = queue.fail(sysconn, task["id"], repr(exc))
                events.emit(
                    sysconn,
                    actor="worker",
                    action="interpret.failed",
                    target_kind="experience",
                    target_id=task["target_id"],
                    outcome="failed",
                    detail={"task_id": task["id"], "error": repr(exc), "status": status},
                )
                logger.warning("任务失败 task=%s: %r", task["id"], exc)
                failed += 1
        return {
            "reclaimed": reclaimed,
            "done": processed,
            "failed": failed,
            "counts": queue.counts(sysconn),
        }
    finally:
        conn.close()
        sysconn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="忆生后台 worker（Walking Skeleton）")
    parser.add_argument("--once", action="store_true", help="处理当前队列后退出")
    parser.add_argument("--limit", type=int, default=None, help="最多处理多少个任务")
    parser.add_argument("--backfill", action="store_true", help="把没有解释的经历排进队列")
    parser.add_argument("--reextract", action="store_true", help="为未覆盖的窗口排再提取任务（P2.5）")
    parser.add_argument("--generator", default=None, help="rule|manual（默认取配置）")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出统计")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s"
    )

    sysconn = store.connect()
    conn = connect()
    try:
        if args.backfill:
            created = enqueue_pending(conn, sysconn)
            print(f"已入队 {created} 条")
            if not args.once:
                return 0
        if args.reextract:
            summary = reextract.enqueue_all(conn, sysconn)
            print(f"再提取入队：{summary['tasks']} 个窗口（{summary['experiences']} 条经历）")
        if args.once or args.backfill or args.reextract:
            stats = run_once(limit=args.limit, generator_kind=args.generator)
            if args.json:
                print(json.dumps(stats, ensure_ascii=False))
            else:
                print(
                    f"回收 {stats['reclaimed']} | 完成 {stats['done']} | 失败 {stats['failed']} | "
                    f"队列 {stats['counts']}"
                )
        return 0
    finally:
        conn.close()
        sysconn.close()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
