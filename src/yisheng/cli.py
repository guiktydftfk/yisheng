"""忆生命令行（Walking Skeleton 的读路径入口）。

为什么不是 HTTP：主应用的端点集合被契约测试写死为 8 条
（``tests/test_schema_contract.py::test_no_cognitive_endpoints``），
新增 ``/ask`` 属于契约变更，需要显式批准。骨架先用 CLI 证明通路，
完整读路径阶段再申请扩端点。

用法::

    python -m yisheng.cli ask "上个月我是不是一直在熬夜"
    python -m yisheng.cli status <experience_id>
    python -m yisheng.cli backlog
"""

from __future__ import annotations

import argparse
import json
import sys

from .db.connection import connect
from .services import read_service, status_service
from .system import queue, store


def _print(payload: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="忆生命令行（Walking Skeleton）")
    sub = parser.add_subparsers(dest="command", required=True)

    ask = sub.add_parser("ask", help="按问题检索经历并给出带出处的回答")
    ask.add_argument("query")
    ask.add_argument("--limit", type=int, default=None)

    status = sub.add_parser("status", help="查看一条经历的持久化与解释状态")
    status.add_argument("experience_id")

    sub.add_parser("backlog", help="查看任务队列与死信")

    args = parser.parse_args(argv)

    if args.command == "ask":
        conn = connect()
        try:
            payload = read_service.ask(conn, args.query, limit=args.limit)
        except ValueError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2
        finally:
            conn.close()
        _print(payload, True)
        return 0

    if args.command == "status":
        conn = connect()
        sysconn = store.connect()
        try:
            payload = status_service.experience_status(conn, sysconn, args.experience_id)
        finally:
            conn.close()
            sysconn.close()
        _print(payload, True)
        return 0 if payload["experience"]["persisted"] else 1

    if args.command == "backlog":
        sysconn = store.connect()
        try:
            payload = queue.backlog(sysconn)
        finally:
            sysconn.close()
        _print(payload, True)
        return 0

    return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
