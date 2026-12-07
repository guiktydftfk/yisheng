# 07 · Walking Skeleton 设计（第一段代码的规格）

> 对应审查意见第 9 条：阶段顺序改为 **Walking Skeleton → P2.5 → 完整读路径 → …**
> **本文件是规格，不是实现。未写任何代码。**
> 目的：用一条最小的、端到端可跑的路径，验证架构是否成立。

---

## 一、它是 / 不是

| 是 | 不是 |
|---|---|
| 一条能跑通的最小路径：经历→队列→解释→覆盖→检索→带出处回答 | 不是 P2.5（不分段、不重提取） |
| 验证 B1/B2/B9 + 队列 + B0-lite | 不是完整读路径（不接 LLM 生成回答） |
| **只新增表/视图/端点** | **不改任何现有结构** |

---

## 二、模块边界

| 模块 | 骨架里的状态 | 说明 |
|---|---|---|
| A 认知核心 | **不参与** | 骨架的回答用模板，不调 LLM |
| **B0-lite 读路径** | **新增**（确定性检索 + 证据组织 + 模板回答 + 自检） | 四段中只有"模板生成"这一步，且不含 LLM |
| B1 经历 | **复用，不改** | 复用现有 `POST /observe` |
| B2 解释 | **复用，不改** | 复用现有 Phase 2 管线（rule 或 llm 均可） |
| B3 再提取 | 不参与 | 留给 P2.5 |
| B4/B5/B6 | 不参与 | 留给后续阶段 |
| B9 元记忆 | **新增**（`events` 表 + 视图） | 只记录，不推断 |
| C4 队列 | **新增**（`tasks` 表 + worker） | |
| C8 快照 | **新增**（`snapshots` 表，骨架只写不用） | |
| C11 策略 | **新增**（`policies` 表） | 调度参数以"实验配置"身份进入 |

---

## 三、数据结构（仅新增，不改旧表）

```sql
-- 1) 任务队列
CREATE TABLE tasks (
  id           TEXT PRIMARY KEY,
  kind         TEXT NOT NULL,      -- 'interpret' | 'reindex'（骨架只这两种）
  target_id    TEXT NOT NULL,      -- experience_id
  payload      TEXT,               -- JSON，骨架为 {}
  priority     INTEGER NOT NULL DEFAULT 0,
  status       TEXT NOT NULL,      -- queued|leased|done|failed|dead
  attempts     INTEGER NOT NULL DEFAULT 0,
  lease_until  TEXT,
  last_error   TEXT,
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL
);
CREATE INDEX idx_tasks_status_pri ON tasks(status, priority DESC, created_at);
CREATE UNIQUE INDEX idx_tasks_open ON tasks(kind, target_id) WHERE status IN ('queued','leased');

-- 2) 元记忆事件（只追加）
CREATE TABLE events (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  at             TEXT NOT NULL,
  actor          TEXT NOT NULL,     -- 'api' | 'worker' | 'b0'
  action         TEXT NOT NULL,     -- 'experience.created' | 'interpret.done' | ...
  target_kind    TEXT,
  target_id      TEXT,
  policy_id      TEXT,
  model_digest   TEXT,
  prompt_version TEXT,
  outcome        TEXT,              -- ok|degraded|failed
  detail         TEXT               -- JSON
);
CREATE INDEX idx_events_action_at ON events(action, at);

-- 3) 策略（含实验开关）
CREATE TABLE policies (
  id           TEXT PRIMARY KEY,    -- 'pol-0001'
  label        TEXT NOT NULL,
  model_digest TEXT,
  prompt_version TEXT NOT NULL,
  capacity_min INTEGER, capacity_max INTEGER,
  window_chars INTEGER, overlap_chars INTEGER,
  drop_ratio_max REAL,
  experimental INTEGER NOT NULL DEFAULT 1,   -- 1=实验配置，未固化为规则
  notes        TEXT,
  created_at   TEXT NOT NULL
);

-- 4) 快照
CREATE TABLE snapshots (
  id             TEXT PRIMARY KEY,
  label          TEXT,
  db_path        TEXT NOT NULL,
  event_seq      INTEGER NOT NULL,   -- 截止到哪条事件
  head_map       TEXT NOT NULL,      -- JSON {experience_id: interpretation_id}
  model_digest   TEXT,
  prompt_version TEXT,
  policy_config  TEXT,               -- JSON，整份 policies 快照
  created_at     TEXT NOT NULL
);
```

### 3.1 覆盖率视图（关键：文本覆盖 vs 语义覆盖）

```sql
CREATE VIEW v_coverage AS
SELECT
  e.id AS experience_id,
  LENGTH(e.content) AS total_chars,
  COALESCE(SUM(MIN(LENGTH(e.content),
      json_extract(i.generator_meta,'$.input_range[1]'))
    - json_extract(i.generator_meta,'$.input_range[0]')), 0) AS processed_chars,
  CASE WHEN LENGTH(e.content)=0 THEN NULL
       ELSE ROUND(COALESCE(SUM(MIN(LENGTH(e.content),
            json_extract(i.generator_meta,'$.input_range[1]'))
          - json_extract(i.generator_meta,'$.input_range[0]')),0)
          * 1.0 / LENGTH(e.content), 3)
  END AS coverage_textual,
  NULL AS coverage_semantic,          -- 见下
  'not_available' AS semantic_status
FROM experiences e
LEFT JOIN interpretation_heads h ON h.experience_id = e.id
LEFT JOIN interpretations i ON i.experience_id = e.id
GROUP BY e.id;
```

**必须把两者分开**（审查意见 10）：

| | 定义 | 能否算 |
|---|---|---|
| **textual coverage** | 被处理过的字符 / 总字符 | ✅ 可算（`input_range` 并集） |
| **semantic coverage** | 被提取出的"有意义命题" / 实际命题总数 | ❌ **现在算不出来**（分母需要人工 gold） |

**处理方式**：视图里 `coverage_semantic` 恒为 `NULL`，`semantic_status='not_available'`。
**不允许**用"facts 条数"冒充语义覆盖率——那会重演"精确率测的是标注覆盖率"的错误。

> `[研究假设]` 语义覆盖率的可能代理指标：① 每 100 字的事实密度 vs 语料中位数；
> ② "未被任何引文覆盖的实词比例"。两者都需要实验验证，骨架阶段不实现。

### 3.2 片段解释不退场（审查意见 10）

合并版生成后：
- **head 指向合并版**（保持每经历一个 head）；
- **片段解释保留 `input_range`，仍然可查**，状态标记为 `partial`；
- 读路径（B0）默认查 head，但**允许 `?include_partial=1`** 查全部版本。

> 依据：Head 不能成为唯一事实来源——否则一次失败的合并会"抹掉"前面所有工作。

---

## 四、接口（**CLI，不是 HTTP**）

> **为什么不用 HTTP**：契约测试 `test_schema_contract.py::test_no_cognitive_endpoints`
> 断言 OpenAPI 端点集合**恰好 8 条**。新增 `/ask` 或 `/status` 属于契约变更，需要显式批准。
> 骨架阶段不动契约，改用 CLI 证明通路；完整读路径阶段再申请扩端点。

| 命令 | 等价于 | 说明 |
|---|---|---|
| `python -m yisheng.worker --once` | 后台处理 | 处理当前队列后退出 |
| `python -m yisheng.worker --backfill` | 补队列 | 把没有解释的经历全部入队 |
| `python -m yisheng.cli status <id>` | 原 `/status` | 持久化状态 + 解释状态 |
| `python -m yisheng.cli ask "问题"` | 原 `/ask` | 带出处的模板回答 |
| `python -m yisheng.cli backlog` | 运维 | 队列计数 + 死信 |

### 4.1 `status` 输出（区分持久化与解释）

```json
{
  "experience": {"id": "…", "persisted": true, "created_at": "…", "chars": 62},
  "interpretation": {
    "status": "queued|running|done|none",
    "head_id": "…",
    "versions": 1,
    "versions_without_range": 0,
    "coverage_textual": 1.0,
    "coverage_semantic": null,
    "semantic_status": "not_available",
    "attempts": 0,
    "last_error": null
  }
}
```

**语义要求**（审查意见 5）：`persisted=true` 只说明**经历已落库**；
`interpretation.status` 才是**解释处理**的状态。两者不得混为一个字段。

### 4.2 `ask` 输出

```json
{
  "mode": "template",
  "answer": "2026-11-20：「……」",
  "citations": [
    {"experience_id": "…", "interpretation_id": "…", "item_path": "facts[2]",
     "span": [120, 148], "quote": "……", "statement": "……", "recorded_at": "…"}
  ],
  "unanswerable": false,
  "reason": null,
  "tokens": ["三体", "读完"],
  "scanned": 3
}
```

**规则**：
- 每条 citation 在返回前**重新校验** `content[start:end] == quote`，不符即丢弃；
- 一条都组织不出来 → `unanswerable=true`，**不输出无出处的句子**；
- `mode` 目前只有 `template`（骨架不接 LLM）。

---

## 五、冻结契约影响分析（逐项，含**实施后**的真实结论）

| 项 | 是否触碰契约 | 依据 / 实施结果 |
|---|---|---|
| `tasks`/`events`/`policies`/`snapshots` 表 | ❌ 不触碰 | 放在**独立文件** `data/system.db`；主库仍是 4 张表 |
| 覆盖率计算 | ❌ 不触碰 | 用 Python 算（**不建视图**——`test_no_hidden_objects` 连视图也不许） |
| `GET /experiences/{id}/status` | ⚠️ **会触碰** | `test_no_cognitive_endpoints` 断言端点恰好 8 条 → 改为 CLI |
| `GET /ask` | ⚠️ **会触碰** | 同上 → 改为 CLI |
| worker 进程 | ❌ 不触碰 | 走 service 层，不过 HTTP |
| **`POST /observe` 加字段** | ⚠️ **会触碰** | 冻结测试断言 `set(body) == {id, sequence, recorded_at, occurred_at}`（`test_phase1_contract_frozen.py` L52） |
| SQL 写在业务模块里 | ⚠️ **会触碰** | `test_sql_only_in_repository_module`：只有 `repository.py` 可含 SQL → 语句全部移入 `system/queries.sql` |

**实施后结论**：对现有契约的修改 = **0**。
四处"想当然会触碰"的地方，全部改成了加法（独立库 / CLI / SQL 文件）。

> 这三道闸门（表集合、端点集合、SQL 位置）是 Phase 1/2 留下的护栏，
> 它们在实施过程中确实拦住了三次"顺手改一下"。

---

## 六、验收标准（可测）

| # | 验收项 | 判定方式 | 阈值 |
|---|---|---|---|
| W1 | 批量入队全跑完 | 200 条经历入队，等 worker 跑完；`tasks.status='done'` 计数 | 200/200 |
| W2 | worker 崩溃可续跑 | 跑到一半 `kill -9` 重启，`lease_until` 过期后自动回收 | 无丢失、无重复完成（除重试） |
| W3 | 死信可查 | 造 3 次失败的任务，检查 `status='dead'` 且 `GET /meta/backlog` 可见 | 1/1 |
| W4 | 文本覆盖率正确 | 手算 `processed_chars/total_chars` 与视图一致 | 误差 0 |
| W5 | 语义覆盖率不撒谎 | 视图返回 `NULL` + `not_available` | 100% |
| W6 | 回答必有出处 | 任意 `/ask` 结果，逐条 `content[start:end]==quote` | 100% |
| W7 | 无出处则拒答 | 问一件库中没有的事 | `unanswerable=true` |
| W8 | 旧契约不变 | 现有 **413 项测试全绿**；冻结 24 项未改；`/observe` 响应字段集不变 | 100% |
| W9 | 片段不退场 | 造两条不同 `input_range` 的解释，head 指后者，前者仍可查 | 是 |

---

## 七、明确不在骨架内

| 不做 | 原因 |
|---|---|
| 分段再提取（P2.5） | 骨架只为验证通路 |
| LLM 生成回答 | 先证明"每个字都有出处" |
| 关联/信念/巩固 | 后续阶段 |
| 语义覆盖率计算 | 分母不可得，先留空 |
| 向量检索 | 先确定性检索 |

---

## 八、风险

| 风险 | 影响 | 处理 |
|---|---|---|
| API 与 worker 共用 SQLite | 并发写冲突 | WAL + `busy_timeout` + 单写者（worker 串行） |
| 模板回答很"笨" | 演示效果差 | 骨架不追求语言质量，验收只看出处 |
| `lease` 回收导致重复执行 | 重复解释 | 已有 `UNIQUE(kind,target_id)` open 约束挡一层 |
| Windows 后台进程 | 容易被误关 | 骨架只支持 `--once`，手工触发 |
