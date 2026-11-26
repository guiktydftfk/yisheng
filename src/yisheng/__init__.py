"""忆生 (Living Memory) — Phase 1: Experience Stream + Phase 2: Experience Interpretation.

Phase 1 的唯一职责：**把原始经历原样、不可改地记下来**。
Phase 2 的唯一新增：**把解释也原样、按版本追加地记下来**，并让「当前解释」成为一个
可追溯的指针，而不是覆盖式字段。

两者都不做：跨经历关联（Phase 3）、整合与遗忘（Phase 4）、信念修正（Phase 5–6）、
自我模型与持续学习（Phase 7）。
"""

from __future__ import annotations

__all__ = ["__version__", "__phase__"]

__version__ = "0.2.0"
__phase__ = "Phase 1 — Experience Stream + Phase 2 — Experience Interpretation"
