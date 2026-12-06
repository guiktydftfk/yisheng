"""忆生的业务端点。

Phase 1（经历）4 条：
    POST /observe · GET /experiences · GET /experiences/{id} · GET /health

Phase 2（解释）4 条：
    POST /interpretations · GET /interpretations/{id}
    GET /experiences/{id}/interpretation（当前解释）
    GET /experiences/{id}/interpretations（全部历史）

Phase 3 读路径 3 条（C2 变更，2026-12-06 批准）：
    GET /ask（检索 + 带出处的回答）· GET /experiences/{id}/status · GET /meta/backlog

明确**不实现**（任何加进来的都是契约变更）：
  ❌ DELETE /experiences/{id}
  ❌ PUT / PATCH /experiences/{id}
  ❌ PUT / PATCH / DELETE /interpretations/{id}
  ❌ 任何跨经历关联、整合、信念、认知、向量接口（读路径只放行"检索"）
  ❌ 任何"自动/隐式"生成解释的行为（只有显式 POST 或 worker 才会写解释）

端点数量固定为 11。`/health` 的 `probe` 是**查询参数**，不是新端点。
"""

from __future__ import annotations

import sqlite3
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query

from .. import config
from ..models import (
    Experience,
    ExperiencePage,
    HealthResponse,
    InterpretRequest,
    Interpretation,
    InterpretationPage,
    InterpretationResponse,
    ObserveRequest,
    ObserveResponse,
)
from ..services import experience_service, interpretation_service, read_service, status_service
from ..system import queue
from .deps import get_conn, get_system_conn

router = APIRouter()


def _require_uuid(value: str, label: str = "id") -> None:
    """把「不是合法 UUID」明确映射为 400，而不是让它掉进 404 或 500。"""
    try:
        uuid.UUID(value)
    except (ValueError, AttributeError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=f"{label} 不是合法的 UUID") from exc


@router.post("/observe", response_model=ObserveResponse, status_code=201)
def observe(payload: ObserveRequest, conn: sqlite3.Connection = Depends(get_conn)) -> ObserveResponse:
    """记录一条原始经历。

    ``metadata`` 按**原始字符串**接收与存储：不解析、不校验内部结构。
    """
    result = experience_service.record_experience(
        conn,
        content=payload.content,
        source=payload.source,
        context=payload.context,
        outcome=payload.outcome,
        occurred_at=payload.occurred_at,  # 已由 validator 归一化为 UTC 字符串，或未带时区的 datetime
        metadata=payload.metadata,        # 原样字符串，不做任何序列化
    )
    return ObserveResponse(**result)


@router.get("/experiences", response_model=ExperiencePage)
def list_experiences(
    limit: int = Query(config.DEFAULT_PAGE_LIMIT),
    cursor: str | None = Query(None),
    conn: sqlite3.Connection = Depends(get_conn),
) -> ExperiencePage:
    """按 ``sequence DESC`` 键集分页列出经历**摘要**。

    列表不返回 ``content`` 全文，只返回 ``content_length`` / ``content_preview`` /
    ``content_truncated``。完整内容请用 ``GET /experiences/{id}``。

    范围校验只在服务层做一处（``validate_limit``），失败映射为 422。
    """
    page = experience_service.list_experiences(conn, limit=limit, cursor=cursor)
    return ExperiencePage(**page)


@router.get("/experiences/{experience_id}", response_model=Experience)
def get_experience(experience_id: str, conn: sqlite3.Connection = Depends(get_conn)) -> Experience:
    """按永久 ID 取单条完整经历（含 content 全文），并校验数据完整性。"""
    try:
        uuid.UUID(experience_id)
    except (ValueError, AttributeError, TypeError) as exc:
        raise HTTPException(status_code=400, detail="id 不是合法的 UUID") from exc

    row = experience_service.get_experience(conn, experience_id)
    if row is None:
        raise HTTPException(status_code=404, detail="经历不存在")
    return Experience(**row)


@router.get("/health", response_model=HealthResponse)
def health(
    probe: str | None = Query(None, description="传 'write' 时才执行一次真实写入探测"),
    conn: sqlite3.Connection = Depends(get_conn),
) -> HealthResponse:
    """健康检查。不含任何认知功能。

    * 默认：**不做任何写入**，``db_writable`` 通常为 ``null``（无法判断）。
    * ``?probe=write``：做一次事务内真实写入并回滚，给出确证结论。

    为什么不默认探测：真实写入会与正常经历写入争抢写锁，且默认频繁写入没有必要。
    """
    probe_write = (probe or "").lower() == "write"
    return HealthResponse(**experience_service.health(conn, probe_write=probe_write))


# ---------------------------------------------------------------------------
# Phase 2：解释（只读原始经历，只追加解释）
# ---------------------------------------------------------------------------

@router.post("/interpretations", response_model=InterpretationResponse, status_code=201)
def create_interpretation(
    payload: InterpretRequest,
    conn: sqlite3.Connection = Depends(get_conn),
) -> InterpretationResponse:
    """为一条原始经历生成一个**新的解释版本**，并把它设为当前解释。

    * ``generator_kind="rule"``：内置规则生成（确定性），不接受外来正文；
    * ``generator_kind="manual"``：由调用方给出正文。

    旧版本不会被覆盖：历史全部保留，只有「当前指针」前进一格。
    """
    _require_uuid(payload.experience_id, "experience_id")
    result = interpretation_service.create_interpretation(
        conn,
        experience_id=payload.experience_id,
        generator_kind=payload.generator_kind,
        content=payload.content,
        generator_params=payload.generator_params,
    )
    return InterpretationResponse(**result)


@router.get("/interpretations/{interpretation_id}", response_model=Interpretation)
def get_interpretation(
    interpretation_id: str,
    conn: sqlite3.Connection = Depends(get_conn),
) -> Interpretation:
    """按永久 ID 取一条解释（含全文与三个派生状态）。"""
    _require_uuid(interpretation_id)
    row = interpretation_service.get_interpretation(conn, interpretation_id)
    if row is None:
        raise HTTPException(status_code=404, detail="解释不存在")
    return Interpretation(**row)


@router.get(
    "/experiences/{experience_id}/interpretation",
    response_model=Interpretation,
)
def get_current_interpretation(
    experience_id: str,
    conn: sqlite3.Connection = Depends(get_conn),
) -> Interpretation:
    """取某条经历**当前**的解释（没有则为 404）。"""
    _require_uuid(experience_id, "experience_id")
    row = interpretation_service.get_current(conn, experience_id)
    if row is None:
        raise HTTPException(status_code=404, detail="该经历还没有解释")
    return Interpretation(**row)


@router.get(
    "/experiences/{experience_id}/interpretations",
    response_model=InterpretationPage,
)
def list_interpretations(
    experience_id: str,
    limit: int = Query(config.DEFAULT_PAGE_LIMIT),
    cursor: str | None = Query(None),
    conn: sqlite3.Connection = Depends(get_conn),
) -> InterpretationPage:
    """按 ``sequence DESC`` 键集分页列出某条经历的全部解释历史。"""
    _require_uuid(experience_id, "experience_id")
    page = interpretation_service.list_interpretations(
        conn, experience_id=experience_id, limit=limit, cursor=cursor
    )
    return InterpretationPage(**page)


# ---------------------------------------------------------------------------
# 读路径（C2 批准，2026-12-06；端点总数 8 → 11）
#
# 三个端点都是**只读**、幂等、无副作用：
#   GET /ask                       —— 检索 + 证据组织 + 模板回答 + 来源自检
#   GET /experiences/{id}/status   —— 区分"经历已落库"与"解释已完成"
#   GET /meta/backlog              —— 队列 / 死信（只读 system.db）
#
# 禁止语义清单**未放宽**：关联、信念、认知、向量、整合仍然禁止。
# ---------------------------------------------------------------------------


@router.get("/ask")
def ask(
    q: str = Query(..., description="问题（≤200 字符）"),
    limit: int | None = Query(None, ge=1, le=config.ASK_MAX_LIMIT),
    conn: sqlite3.Connection = Depends(get_conn),
) -> dict:
    """按问题检索经历，返回**每句都有出处**的回答；没有证据就明说没有。"""
    text = (q or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="查询不能为空")
    if len(text) > config.ASK_MAX_QUERY_CHARS:
        raise HTTPException(
            status_code=400,
            detail=f"查询过长（>{config.ASK_MAX_QUERY_CHARS} 字符）",
        )
    return read_service.ask(conn, text, limit=limit)


@router.get("/experiences/{experience_id}/status")
def get_experience_status(
    experience_id: str,
    conn: sqlite3.Connection = Depends(get_conn),
    sysconn: sqlite3.Connection = Depends(get_system_conn),
) -> dict:
    """一条经历的处理状态：``persisted`` 与 ``interpretation.status`` 分开。"""
    _require_uuid(experience_id, "experience_id")
    payload = status_service.experience_status(conn, sysconn, experience_id)
    if not payload["experience"]["persisted"]:
        raise HTTPException(status_code=404, detail="经历不存在")
    return payload


@router.get("/meta/backlog")
def get_meta_backlog(
    limit: int = Query(50, ge=1, le=200),
    sysconn: sqlite3.Connection = Depends(get_system_conn),
) -> dict:
    """队列计数与死信明细（只读系统库）。"""
    return queue.backlog(sysconn, limit=limit)


# 显式拒绝修改类动作：语义上给出 405，而不是让路由落到 404 或 500。
# 注意：这只保护**业务接口**；外部程序直接改 SQLite 文件不在保护范围内。
@router.delete("/experiences/{experience_id}")
@router.put("/experiences/{experience_id}")
@router.patch("/experiences/{experience_id}")
def _forbidden_modification(experience_id: str) -> None:  # noqa: ARG001
    raise HTTPException(
        status_code=405,
        detail="原始经历是 append-only：不可修改、不可删除。",
    )


@router.delete("/interpretations/{interpretation_id}")
@router.put("/interpretations/{interpretation_id}")
@router.patch("/interpretations/{interpretation_id}")
def _forbidden_interpretation_modification(interpretation_id: str) -> None:  # noqa: ARG001
    raise HTTPException(
        status_code=405,
        detail="解释是 append-only：要换一种解释请再 POST 一次，旧版本会保留。",
    )


__all__ = ["router"]
