# 05 · 对 Walking Skeleton 与 Phase 2.5 的影响

> 对应交付项 8。标签见 `README.md`。
> 本文件只做**影响分析**，不改代码。结论：**主库零改动；WS 的队列/worker 需要一层调度适配；
> P2.5 有一个会阻止长文全覆盖的队列唯一键问题，必须先解决。**

---

## 一、当前状态（写这份文档时）

| 组件 | 状态 | 依据 |
|---|---|---|
| Phase 1 经历流 | 冻结 | `Phase1-最终冻结报告.md`；24 项冻结测试 |
| Phase 2 解释 | 已关闭 | `Phase2-验收报告-20261126.md`；413 项基线 |
| Walking Skeleton | **已实现** | `system.db` + worker + CLI + 覆盖率；契约修改 0 处 |
| Phase 2.5 离线再提取 | **已实现（片段版）** | `services/reextract.py` + `worker` 的 `reextract` 分支；不合并、不改 head 语义 |
| 当前测试 | 425 项（索引口径） | `契约索引.md` 2026-11-27 条目 |

> 本轮只做架构研究，未改上述代码。下面的"改动"是**设计建议**，不是已实施。

---

## 二、影响总表

| 区域 | 现状 | 硬件分级需要的改动 | 类型 | 是否动主库 |
|---|---|---|---|---|
| 主库 4 张表 | 冻结 | **不动** | 无 | 否 |
| `generator_meta` | 已有溯源 | 增加 `execution` JSON 键 | 加法 | 否 |
| `system.db` 队列 | `(kind,target_id)` 唯一 | P2.5 多窗口需要含 `span` 的去重键 | **需迁移 system.db** | 否 |
| worker | 直接调 `create_interpretation` | 增加"取模型租约/预算检查/暂停点" | 行为增强 | 否 |
| 任务优先级 | interpret=0，reextract=1 | **纠正优先级倒置**（新经历应高于再提取） | 配置/常量 | 否 |
| 任务状态 | queued/leased/done/failed/dead | 增加 `paused` | 代码枚举 | 否 |
| API 同步 `kind=llm` | 直接调 Provider | 加"Basic 不允许同步/等待预算/503" | 门控 | 否 |
| 读路径 | 跨版本取事实 | 增加 coverage/degraded 提示 | 加法 | 否 |
| 事件 | `events.detail` | 增加调度指标 | 加法 | 否 |
| 测试 | W1–W9 | 增加 W10–W13 | 加法 | 否 |
| Phase 2.5 | 片段解释、不合并 | 按档位分段 + 调度 + 多窗口 | 行为增强 | 否 |

---

## 三、Walking Skeleton 的影响

### 3.1 什么保持不变（重要）

- `tasks/events/policies/snapshots` 四张表的结构与语义；
- `worker --once` / `--backfill` / `--reextract` 的 CLI 形态；
- `queue` 的租约/重试/死信语义；
- `coverage` 的 textual/semantic 分离（semantic 仍为 NULL）；
- `read_service.ask` 的"每条引用重新校验"；
- Phase 1 冻结契约、Phase 2 追加语义、端点集合；
- 主库表集合 `{experiences, schema_version, interpretations, interpretation_heads}`。

### 3.2 需要增加的适配（逐项）

#### ① worker 取"模型租约"（仅 LLM 任务）

现状：`worker.run_once` 直接 `create_interpretation(... generator_kind="llm")`；
模型不可用/忙时，每个任务失败重试 3 次，可能把队列拖成死信。

设计：

```
for task in queue:
    if task needs LLM:
        lease = scheduler.acquire(profile, priority=task.priority, deadline=...)
        if not lease:
            requeue/degrade; continue
        try:
            create_interpretation(..., provider=lease.provider)
        finally:
            scheduler.release(lease)
    else:
        create_interpretation(... generator_kind="rule")
```

- rule/manual 任务**不经过** scheduler；
- LLM 任务先做预算检查，再做生成；
- 模型不可用时**快速失败**（circuit breaker），不把 100 个任务各重试 3 次。

#### ② 任务优先级纠正

现状（`worker.py` / `reextract.py`）：

| 任务 | 当前 priority | 实际语义 |
|---|---:|---|
| `interpret`（新经历） | 0 | 应高于再提取 |
| `reextract`（P2.5） | 1 | 应低于新经历 |

`tasks.pick` 是 `ORDER BY priority DESC`，所以 **P2.5 会先于新经历解释**。
这是优先级倒置：用户刚写的内容应该先被理解，历史长文再提取可以等。

建议：

| 任务 | 建议 priority |
|---|---:|
| P0 交互 | 40 |
| P1 同步解释 | 30 |
| P2 新经历 interpret | 20 |
| P3 reextract/consolidate | 10 |
| P4 research | 0 |

> 这是 system.db 的**数据值**变更，不是表结构变更；但旧任务行需要一次性重标（可选）。

#### ③ `paused` 状态

现状 `STATUSES = ("queued","leased","done","failed","dead")`。

设计：增加 `paused`（代码枚举 + `counts` 初始化 + `backlog` 展示）。
- 暂停时不占 lease；
- 恢复时 `paused → queued`；
- 不修改表结构（status 是 TEXT，无 CHECK）。

#### ④ Basic 档的 LLM 门控

现状：`YISHENG_LLM_ENABLED=0` 时 `build_provider` 返回 None，
`create_interpretation` 抛 `ModelUnavailableError`；worker 把它当任务失败。

设计：
- Basic 默认 `worker.generator=rule`；
- 如果队列里有 `reextract`/`llm` 任务：**不领取**，标记 `feature_unavailable`，或转 rule（取决于任务）；
- API 同步 `kind=llm`：Basic 直接 503，附"当前 Basic 档，请用 rule 或启用可选模型"；
- 不允许"任务失败→重试→死信"作为缺模型的处理方式。

#### ⑤ 前台优先

WS 是 CLI/worker，前台指 HTTP API。设计：
- API 写入/读取永远不经过 scheduler；
- API 的同步 LLM 解释在 6/8 GB 上可配置为 `queue_only`（返回 202 + 任务 id）或 `sync`（等待 ≤60 s）；
- 后台 worker 每完成一段检查 `foreground_waiting`；有前台等待则 `paused` 剩余段。

#### ⑥ 事件指标

在现有 `events.detail` 增加：

```json
{"task_id":"…","interpretation_id":"…","execution":{"queue_wait_ms":0,"load_ms":2200,
 "prefill_ms":740,"decode_ms":17900,"peak_vram_mib":4415,"preempted":false}}
```

不新增表；`detail` 是 JSON TEXT。

### 3.3 建议新增的验收（W10–W13）

| # | 验收 | 判定 | 阈值 |
|---|---|---|---|
| W10 | 后台不阻塞前台 | 后台 100 个 reextract 任务运行时，测 `/observe` 与模板 `/ask` | 写入 P95 <100 ms；模板 ask <200 ms；与空闲差异 <20% |
| W11 | 无模型也能跑 | 关闭 LLM，跑核心路径 + 100 条 rule 解释 | 0 失败；无 500；LLM 端点 503 |
| W12 | 暂停/恢复不重复 | 跑 10 个分段任务，中途 pause + kill + restart | 覆盖率正确；无重复解释（按 span 去重）；无丢失 |
| W13 | 档位切换不毁数据 | 8 GB 写的解释在 6 GB/rule 模式下读取 | 全部可读；head/stale 正确；无迁移 |

### 3.4 不建议做的事

| 不做 | 理由 |
|---|---|
| 给 `tasks` 加 `vram`/`device` 列 | 档位是执行元数据，放 payload/policies 即可 |
| 给主库加 `tier` 列 | 违反"档位不改变数据结构" |
| 把 scheduler 做成独立服务 | 单机单用户，进程内调度足够 |
| 让 worker 自己拉模型进程 | 生命周期应集中在一个 scheduler，避免多进程抢显存 |
| 在 worker 里实现优先级抢占 token | llama.cpp 不支持可靠暂停；按段边界即可 |

---

## 四、Phase 2.5 的影响（含一个必须先修的问题）

### 4.1 当前实现是什么

`[已有实现]`

- `reextract.plan_windows`：按 `LLM_INPUT_CHAR_LIMIT`（2,000 字）切窗，重叠 100 字；
- 只排"覆盖不足"的窗口；
- 每段写一份**新解释**，`input_range` 标明范围；
- **不合并、不删除、不改 head 语义**；
- 读路径 `read_service.ask` 跨版本取 facts；
- 不新增表/列/端点。

> 注意：`长文再提取-可行性分析` 曾建议"片段 + 合并版"（方案 A）；当前实现选择**不合并**（F7），
> 由读路径跨版本取事实。本专题不改变这个选择，只增加"按档位分段 + 调度"。

这与硬件分级**天然兼容**：片段解释就是 append-only，档位只影响"谁来生成、多快、多大段"。

### 4.2 阻塞问题：多窗口入队被唯一键合并

`[已有实现]` 的 `queue.enqueue` 用 `(kind, target_id)` 去重，
`tasks` 表也有同样的部分唯一索引：

```sql
CREATE UNIQUE INDEX idx_tasks_open ON tasks(kind, target_id)
  WHERE status IN ('queued','leased');
```

P2.5 对同一经历的不同窗口调用 `queue.enqueue(kind="reextract", target_id=experience_id, payload={"span":[a,b]})`。
**第二个窗口会被当成"已有未完成任务"而丢弃**。

后果（按当前代码推算）：

| 文档长度 | 需要窗口 | 实际入队 | 处理后的覆盖率 |
|---:|---:|---:|---:|
| 3,600–4,000 字 | 1（首段已覆盖） | 1 | 100% ✅（现有测试用的就是这种量级） |
| 5,106 字（real-12） | 2（[1900,3900]、[3800,5106]） | **1** | **~76%** ❌ |
| 10,000 字 | 5–6 | **1** | **~20%** ❌ |

> 这不是硬件问题，是 P2.5 产品化的**阻塞项**。现有测试 `test_reextract_reaches_full_coverage`
> 用的是 3,600 字文本，恰好一个窗口就能补满，所以没有暴露。

#### 两个修法

| 方案 | 做法 | 优点 | 缺点 |
|---|---|---|---|
| **A（推荐）** | `tasks` 增加 `dedupe_key`；interpret 用 `target_id`，reextract 用 `target_id + ":" + span`；唯一索引改为 `(kind, dedupe_key)` | 每窗口独立调度/重试/暂停；最干净 | 需要 system.db 迁移（不影响主库） |
| **B（无迁移）** | 一个经历一个任务，`payload` 存 `windows` + `cursor`；worker 逐窗处理，更新 cursor | 不改表 | 任务变长；暂停/重试粒度粗；payload 需要 UPDATE |

**建议 A**：与调度器"每段一个任务"天然一致；迁移只在 `system.db`，主库零改动。
**如果本轮不想动 system.db**：先做 B，但必须在文档里写明"任务级暂停，不保证窗口级"。

### 4.3 按档位分段

| 档位 | 默认窗口 | 重叠 | 理由 |
|---|---:|---:|---|
| Basic（7B CPU） | 1,000–1,200 字 | 100 | 2K 字在 CPU 上 ~80–105 s；缩短段以控制单任务时长 |
| Basic（3B CPU） | 1,500 字 | 100 | ~25–35 s/段 |
| Standard 6 GB（3B） | 1,200–1,500 字 | 100 | 给输出留足 ctx；控制单段 ≤30 s |
| Standard 6 GB（7B ngl20） | 1,000–1,200 字 | 100 | 16 tok/s，段太长会拖前台 |
| Standard 8 GB（7B） | **2,000 字** | 100 | 现有实验口径；~20–30 s/段 |
| Research 12 GB+（7B/14B） | 2,000 字 | 100 | 质量优先；可夜间跑 |

> **窗口变小不会自动降低召回**：P2.5 的收益来自"覆盖更多段"，不是"每段更长"。
> 但窗口越小，段数/固定开销越多；成本会上升（现有实验：段数比总字数更能预测成本）。

### 4.4 调度与暂停/恢复

```mermaid
flowchart LR
    A[覆盖率<100%] --> B[按档位切窗]
    B --> C[每窗一个任务<br/>priority=P3]
    C --> D{前台空闲?}
    D -->|否| E[等待/暂停]
    D -->|是| F[取模型租约 → 生成]
    F --> G[校验 → 写片段解释]
    G --> H[更新覆盖率]
    H --> A
    F -->|失败| I[重试/死信；缺口保留]
```

- 每段独立事务；失败只影响该段；
- 暂停在段边界；当前段完成并写库；
- 重启后按 `input_range` 并集续跑；已覆盖窗口不再排；
- 死信段的覆盖缺口保留，**不得**用旧 head 冒充全文覆盖。

### 4.5 成本估算（按档位）

以 5,000 字文档为例（约 3 段 @2,000 字 / 5 段 @1,200 字）：

| 档位/模型 | 单段耗时 | 段数 | 总耗时 | 夜间 6 h 可处理 |
|---|---:|---:|---:|---:|
| 8 GB / 7B | 20–30 s | 3 | **60–90 s** | ~240–360 篇 |
| 6 GB / 3B | 10–15 s | 5 | **50–75 s** | ~290–430 篇 |
| 6 GB / 7B ngl20 | 25–35 s | 5 | **125–175 s** | ~120–170 篇 |
| CPU / 7B | 40–50 s | 5 | **200–250 s** | ~85–110 篇 |
| CPU / 3B | 20–25 s | 5 | **100–125 s** | ~170–215 篇 |

`[估算]` 基于本机 7B 实测速度 + 3B 参数外推；不含排队/加载；实际按 0.7–0.9 折减。
**结论**：CPU 7B 的 P2.5 只能"慢慢补"，不能作为默认；Basic 默认 rule，不默认 P2.5。

### 4.6 P2.5 验收（按档位）

| # | 项目 | 8 GB | 6 GB | CPU |
|---|---|---|---|---|
| P1 | 5,000 字覆盖率 | 100% | 100% | 100% |
| P2 | 召回提升 | ≥15pp | 未测 | 未测 |
| P3 | 跨段重复 | <25% | <25% | <25% |
| P4 | 精确率下降 | <5pp | <5pp | <5pp |
| P5 | 前台影响 | P95 写入 <100 ms | 同左 | 同左 |
| P6 | 暂停/恢复 | 无重复/丢失 | 同左 | 同左 |

> 现有 P2.5 只在 2 篇长文上验证（+21/+31pp）；6 GB/CPU 的分段收益**没有测过**，
> 不能把 8 GB 的数字直接套到 3B 上。
> 表中的 P1–P6 是**修复 §4.2 多窗口问题之后**的验收目标；当前实现对 5,106 字只能到 ~76%。

---

## 五、对 Phase 3 的连带影响（简要）

| 影响 | 说明 |
|---|---|
| 部分覆盖 | `ask` 必须能说"这条经历只读了前 40%"，不能把"未提取"说成"没有" |
| 降级回答 | 模型不可用/超预算 → `mode=template`，仍带引用；不得无出处 |
| 档位提示 | 回答可带 `execution.tier`，让用户知道"这是 3B 答的" |
| 检索不依赖模型 | 关键词/时间/实体检索必须在 Basic 可用 |
| 证据优先 | 跨版本取 facts 时，优先 verified；degraded 需标注 |

---

## 六、实施顺序与回滚

| 步 | 内容 | 风险 | 回滚 |
|---:|---|---|---|
| 1 | 配置/档位探测 + 预算计算（只读） | 低 | 删配置 |
| 2 | 优先级纠正 + `paused` 状态 | 低 | 改回常量 |
| 3 | LLM 任务取租约 + 快速失败 | 中 | 关 scheduler，回直调 |
| 4 | P2.5 多窗口去重键（system.db 迁移） | 中 | 迁回/清 system.db |
| 5 | 前台等待预算 + 模板降级 | 中 | 调大预算/关开关 |
| 6 | 研究级 Adapter/索引门控 | 高 | 默认关闭 |

**顺序理由**：先做 1–2（不改行为），再做 3（模型路径），最后做 4（P2.5）。
不要先做 6；研究功能最容易把基础路径拖坏。

---

## 七、待确认

| # | 问题 | 选项 |
|---|---|---|
| 1 | P2.5 多窗口去重：A（加 `dedupe_key`）还是 B（payload 队列） | 建议 A；B 可作过渡 |
| 2 | Basic 是否允许可选的 3B/7B 后台解释 | 建议允许 3B；7B 仅专家模式 |
| 3 | 6 GB 档默认 3B，还是允许用户强制 7B 全量 | 建议默认 3B；7B 需显式 `allow_7b_on_6g=true` |
| 4 | 同步 `kind=llm` 在 8 GB 上是否保留 | 建议保留但限 60 s；超时 504，不自动降级写库 |
| 5 | P2.5 的优先级是否低于新经历 | 建议是（P3 < P2） |

---

## 八、一句话

**WS 已经证明"没有模型也能跑"；P2.5 已经证明"分段能提升召回"。**
硬件分级要做的不是重写它们，而是：**给 LLM 任务加一个会算预算、会让路、会恢复的调度器；
把 P2.5 的多窗口从"一个经历一个任务"改成"一个窗口一个任务"。**
