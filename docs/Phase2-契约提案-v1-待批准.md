# 忆生 · Phase 2 — 经历解释（Experience Interpretation）

> **状态：契约提案 v1 —— 已批准（2026-11-20，D1–D5 全部「按建议」），已按此实现**
> 批准依据与范围见 `Phase2-审批记录-20261120.md`（含批准原话、被批准文本的 SHA-256、未批准事项清单）
> 提出时间：2026-11-20
> 依据：总纲七阶段路线（Phase 2 = Experience Interpretation）+ 第 82–88 轮原始决议
> 前置：Phase 1 已结项（目标机 178 passed / 验收 15/15，见 `Phase1-最终冻结报告.md` §十）
> 说明：本文件保留提案原文（不改动），其状态由审批记录确定；实现结果见 `Phase2-实现说明.md`。

---

## 〇、先对齐三件事

### 1. 原始决议里已经写死了 Phase 2 的一条契约

第 82–88 轮（原文见 `01_会话文本导出/会话全文.md` 第 11704 行）：

> 「未来解释层不得覆盖原始经历；**不同版本的解释应保留各自的历史记录，而不是直接覆盖旧版本**。」

这条不是我的发明，是已经拍过的决定。Phase 2 的整个数据模型必须服从它：
**解释是"追加的版本"，不是"可以改的字段"。**

### 2. 那条著名的担忧，在数据模型里怎么落地

> 「三个月后，'我'将不再是原始经历本身，而是解释层的最新状态。」（第 11551 行）

这句话在数据上是准确的。所以 Phase 2 必须先把它**变成一个明确的对象**，而不是一个模糊的默认：

| 概念 | 是什么 | 可变吗 |
|---|---|---|
| `experiences` | 原始经历（材料） | **永不可变**（Phase 1 已保证） |
| `interpretations` | 每一次解释（一条历史记录） | **永不可变**（写入即定稿） |
| `interpretation_heads` | 「某条经历现在的解释是哪一个版本」 | 可改，但**只改指针** |

于是"现在的我"= 一张指针表的结果集，而不是"某些字段被覆盖后的当前值"。
三个月后你随时可以回放：这条经历被解释过几次、每次是什么、什么时候换的。

### 3. Phase 2 不做什么（与总纲一致，写死）

| 不做 | 属哪个阶段 |
|---|---|
| 跨经历关联、相似检索、向量索引 | Phase 3 |
| 记忆整合、遗忘、重要度衰减 | Phase 4 |
| 信念修正、认知状态 | Phase 5–6 |
| 自我模型、持续学习 | Phase 7 |
| **任何写回 `experiences` 的操作** | 永远不允许 |

Phase 2 只回答一个问题：**「这一条经历，被解释成了什么？」**

---

## 一、三条架构契约（Phase 2）

### 契约 P2-1 — 原始经历只读，且必须校验原文哈希

Phase 2 的所有代码**不得写 `experiences` 表**（无 UPDATE / DELETE / ALTER，连注释掉的都不留）。
生成解释时读到的内容必须校验 `content_sha256`；**校验失败就拒绝生成**，不能"先解释再说"。

> 理由：如果解释可以基于一份已经被篡改或替换的原文，那么解释的溯源就是假的。

### 契约 P2-2 — 解释不可变，版本靠追加

- 每条 interpretation 有永久 `id`（UUID v4）与内部 `sequence`（AUTOINCREMENT），与 Phase 1 同构。
- 写入后**不存在**修改端点：`PUT` / `PATCH` / `DELETE` 一律 405。
- 「重新解释」= 写一条新行 + 移动 head，**旧行永远留着**。
- 每行必须记录它解释的是哪条经历的**哪一版内容**（`experience_sha256`）。

### 契约 P2-3 — 溯源完整性胜过可用性

任何一条 interpretation 都能被独立验证：

```
sequence → experience_id → experience_sha256 → （原始经历当前 content_sha256）
```

三种不一致的处理，都必须**显式可见**，不许静默修复：

| 情况 | 处理 |
|---|---|
| `experience_sha256` 与原文当前哈希不符 | 该解释标记为 `stale`（不删、不自动重算），接口显式返回 |
| head 指向不存在的解释 | 拒绝写入（外键 + 服务层双校验） |
| 解释引用的经历不存在 | 拒绝写入（外键） |

---

## 二、数据模型（schema_version = 2）

```sql
-- 新增 1：解释的每一次历史（与 experiences 同构：sequence 内部序号 + id 永久身份）
CREATE TABLE IF NOT EXISTS interpretations (
    sequence          INTEGER PRIMARY KEY AUTOINCREMENT,

    id                TEXT    NOT NULL UNIQUE,   -- UUID v4，永久
    experience_id     TEXT    NOT NULL REFERENCES experiences(id),
    experience_sha256 TEXT    NOT NULL,          -- 生成时看到的原文哈希

    content           TEXT    NOT NULL,          -- 解释内容（形态见 D2）
    content_sha256    TEXT    NOT NULL,          -- 防篡改，算法同 Phase 1

    generator_kind    TEXT    NOT NULL,          -- 'rule' | 'llm' | 'manual'
    generator_version TEXT    NOT NULL,          -- 生成器版本（可复现的关键）
    generator_params  TEXT    NOT NULL,          -- JSON 字符串，原样存，不解析（同 metadata 的规矩）

    status            TEXT    NOT NULL,          -- 'active' | 'superseded' | 'stale' | 'failed'
    recorded_at       TEXT    NOT NULL,          -- 系统生成，客户端不可指定

    CHECK (length(content) > 0),
    CHECK (status IN ('active', 'superseded', 'stale', 'failed'))
);

CREATE INDEX IF NOT EXISTS idx_interp_sequence_desc ON interpretations (sequence DESC);
CREATE INDEX IF NOT EXISTS idx_interp_experience    ON interpretations (experience_id);

-- 新增 2：每条经历"当前"的解释（只存指针，不存档历史）
CREATE TABLE IF NOT EXISTS interpretation_heads (
    experience_id             TEXT PRIMARY KEY REFERENCES experiences(id),
    current_interpretation_id TEXT NOT NULL REFERENCES interpretations(id),
    updated_at                TEXT NOT NULL
);
```

**表集合断言随之变为恰好 `{experiences, schema_version, interpretations, interpretation_heads}`** ——
新增一张表仍然是一次契约变更，必须显式批准（沿用 Phase 1 的做法）。

**迁移**：`schema_version 1 → 2`，只 `CREATE TABLE`，**不 touch `experiences`**。
迁移前后必须能证明 `experiences` 逐行 `content_sha256` 完全一致。

---

## 三、接口（仍是 4 条业务端点，全部监听 127.0.0.1）

| 方法 | 路径 | 作用 |
|---|---|---|
| `POST` | `/interpretations` | 为某条经历生成一个新的解释版本（`{experience_id, generator_*, content?}`） |
| `GET` | `/interpretations/{id}` | 取某一条解释 |
| `GET` | `/experiences/{id}/interpretations` | 取某条经历的全部解释历史（分页，`sequence DESC`，keyset） |
| `GET` | `/experiences/{id}/interpretation` | 取某条经历**当前**的解释（无则 404） |

配套：

- `GET /health` 的 `schema_version` 变为 `2`。
- **不存在**：`PUT/PATCH/DELETE`（405）、任何关联/检索/整合/信念端点（404）、
  任何"自动重新解释"的隐式行为。

> 关于"重新解释"：本提案里它等于「再 POST 一次」，旧行自动变 `superseded`。
> 是否额外提供显式的 `POST /interpretations/{id}/retire`，见 D5。

---

## 四、七条验收要求（Phase 2 版）

| # | 要求 | 可测的判据 | 对应测试 |
|---|---|---|---|
| ① | 原始经历零改动 | 写解释前后 `experiences` 逐行 `content_sha256` 全等；全包静态扫描无指向 `experiences` 的写 SQL | `test_p2_experiences_untouched`、`test_p2_no_write_sql_to_experiences` |
| ② | 解释写入后不可修改 | 无 PUT/PATCH/DELETE 端点（405）；仓储层不导出 update/delete | `test_p2_interpretation_immutable` |
| ③ | 版本追加而非覆盖 | 对同一经历解释 3 次 → 3 行历史，`head` 指向最新，旧行 `status='superseded'` 且内容不变 | `test_p2_version_history_kept` |
| ④ | 溯源可验证 | 每条解释的 `experience_sha256` 与原文一致；不一致 → `stale` 且接口显式返回 | `test_p2_provenance_matches`、`test_p2_stale_detected` |
| ⑤ | 边界不越界 | 表集合恰好 4 张；无关联/检索/整合/信念端点 | `test_p2_table_set_exact`、`test_p2_no_cognitive_endpoints` |
| ⑥ | 生成器可复现 | 同一 `generator_version` + 同一输入 → 同一 `content_sha256`（rule/manual 直接断言；LLM 见 D1） | `test_p2_generator_reproducible` |
| ⑦ | 重启后不变 | 重启后解释、head、历史、`stale` 状态全部保持 | `test_p2_persist_after_restart` |

**回归门槛**：Phase 1 的 178 项测试必须继续全绿，且 `experiences` 的行为零变化。

---

## 五、需要你拍板的 5 个问题

> 每条我都给了建议默认值；你说「按建议」我就按括号里的做。

### D1 — 解释由什么生成？（建议：先 `rule` + `manual`，暂不接 LLM）

Phase 1 与 LLM 物理隔离。Phase 2 若接 LLM，必须记录 provider / model / temperature / 参数，
且"可复现"退化为"可追溯"（LLM 输出不可复现，只能在测试里断言记录字段齐全）。

| 选项 | 后果 |
|---|---|
| **A. rule + manual（建议）** | 完全离线、可复现、验收⑥能硬断言；但解释质量取决于规则 |
| B. 本地模型（ChatGLM3-6B） | 离线但与 Phase 1 的隔离承诺要重新解释；可复现性下降 |
| C. 远程 LLM | 需要网络与密钥；Phase 1 的"不需要外网"优势消失 |

### D2 — 解释的内容形态？（建议：结构化 JSON + 一段人读文本）

| 选项 | 后果 |
|---|---|
| **A. `{summary, tags[], entities[], affect}` + 原文摘要（建议）** | 后续 Phase 3 能直接用；schema 稍复杂 |
| B. 纯自由文本 | 最简单；但 Phase 3 要重新解析 |
| C. 纯标签集合 | 最省；但丢掉"为什么这么解释" |

### D3 — 一条经历同时能有几个「当前」解释？（建议：恰好 1 个）

恰好 1 个 head，历史任意多。想要"多视角并存"就要改 `interpretation_heads` 的主键。

### D4 — 解释怎么触发？（建议：只做显式 `POST`，不做自动）

| 选项 | 后果 |
|---|---|
| **A. 只有显式 POST（建议）** | 边界最干净，Phase 2 不会偷偷变成"后台认知服务" |
| B. 新经历写入后自动解释 | 顺手，但引入了"Phase 1 一有写入就触发认知行为"的耦合 |

### D5 — 「重新解释」和「废止」要不要显式端点？（建议：只要重新 POST，不额外加端点）

| 选项 | 后果 |
|---|---|
| **A. 只有 POST（建议）** | 端点最少；旧版本自动 `superseded` |
| B. 加 `POST /interpretations/{id}/retire` | 能表达"我撤销这个解释但不想给新版本" |

---

## 六、批准后的执行顺序

1. 按本文改造 `schema.sql` + `migrate.py`（`schema_version` 1→2），**只加表**
2. 实现 `interpretation_repository` / `interpretation_service`（SQL 仍只在仓储层）
3. 实现 4 条端点 + 错误映射（沿用 Phase 1 的 `errors.py`）
4. 写 7 组验收测试 + 静态契约测试
5. 跑回归：**178（Phase 1）+ 新增（Phase 2）全绿**
6. 本机跑 `acceptance_check` 的 Phase 2 版本 + 更新文档与冻结报告

预计改动：新增约 6 个源文件、1 个迁移、7 个测试文件；**不改** Phase 1 的任何既有行为。

---

## 七、一句话

**Phase 1 保证"发生过的事不会被改"。Phase 2 要保证"解释过的事也不会被改，而且能看出它解释的是哪一版原文"。**
