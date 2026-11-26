# 忆生 · Living Memory

> **Phase 1 — Experience Stream（连续经历记录系统）｜已冻结（2026-11-23 终审通过）**
> **Phase 2 — Experience Interpretation（经历解释）｜已实现（2026-11-26，2A 已关闭，2B 待签署）**
> 测试：**389 项全绿**　｜　端点：**8 条**（Phase 1 四条 + Phase 2 四条）
> Phase 1 实现时间：2026-11-07　｜　Phase 2 实现时间：2026-11-23 ～ 2026-11-26
> 依据：三条架构契约与七条验收要求；Phase 2 见 `Phase2-实现说明.md` 与 `Phase2-验收报告-20261126.md`

> **⚠️ 2026-11-20 补记（读前必看）**：本文件是 **2026-11-07 的 v1 快照**，其中两处已被后续工作取代：
> 「77 项测试」→ 现为 **218 项全绿**；「列表返回完整 content」→ 现为**列表返回摘要**，完整内容须走 `GET /experiences/{id}`（并校验 `content_sha256`）。
> **Phase 2（解释）已于同日实现**：端点从 4 条变 8 条，解释逐版本追加、永不覆盖，见 `Phase2-实现说明.md`。
> **权威口径**以 `Phase1-最终冻结报告.md`（Phase 1 契约）与 `Phase1-终审报告-20261123.md`（关项裁定）为准；
> Phase 2 见 `Phase2-实现说明.md`。本文的 Phase 1 架构契约本身未变。

---

## Phase 2 是什么（2026-11-26）

Phase 1 只负责"原样记住"；**Phase 2 负责"读懂它"，但绝不改写它**。

一条经历进来后，可以生成一份**解释**：把原文里明确说过的事抽成 `facts`（每条带**逐字引文**与字符偏移），
把推测单独放进 `inferences`（带依据与置信度），信息不足写进 `unknowns`。
解释**逐版本追加、永不覆盖**原始经历，当前版本由 `interpretation_heads` 指向。

| 能力 | 说明 |
|---|---|
| 三种生成器 | `rule`（规则摘要）、`manual`（人工撰写）、`llm`（本地模型） |
| 结构化 | `interp-1`：facts/inferences/unknowns/time，引文必须能在原文逐字定位 |
| 时间解析 | "上周三""2019 年夏天"由**服务端确定性解析**（节气划分季节），不让模型算日期 |
| 容错 | 引文**边缘修复**（标点/标签）+ **分级保真**（verified/repaired/degraded/rejected） |
| 可插拔 | Provider 注册表 + 能力声明；**非本地 Provider 默认拒绝**（数据出境需显式放行） |
| 溯源 | `generator_meta` 记录模型名、权重指纹、提示词版本、输入窗口、保真档位等 20+ 字段 |

### 质量现状（口径必须一起读）

| 样本 | 规模 | 接受率 | 精确率 | 召回 |
|---|---|---|---|---|
| 合成案例 | 15 例 | 100% | 100% | 100% |
| 真实语料（抽样 gold） | 12 篇 | 100% | 不可算 | 51.4% |
| **真实语料（穷举 gold）** | **6 篇 / 157 条** | **100%** | **90.4%** | **29.9%** |

> 这些是**特定样本上的基准**，不是"真实使用中的准确率"。合成案例只证明管道连通；
> 精确率只有穷举标注的 6 篇能算；召回低的主因已定位为"每次写多少条"（容量），
> 已用 A/B 定案（D-007），长文还有第二重"截断损失"（5106 字丢 61%）。

### Phase 2 的关键决策

| 编号 | 决策 |
|---|---|
| D-001 | 用 Qwen2.5-7B-Instruct 取代 ChatGLM3-6B（逐字抄写能力、官方 GGUF 可得） |
| D-002 | 评估数字只能作基准，不得表述为真实准确率 |
| D-003 | 不动 Phase 1 冻结契约，不引入 Phase 3 模块 |
| D-004 | 相对时间与季节由服务端确定性解析 |
| D-005 | 引文可做**边缘**修复，存库仍是原文片段 |
| D-006 | 分级保真：无法核验的条目丢弃，比例 ≤30% 降级保留 |
| D-007 | facts 容量 12–16 条（A/B 留出集验证） |

### 文档从哪读

- 实现：`Phase2-实现说明.md`（§一–§十一 = 11-23 状态，§十二 = 11-26 演进）
- 验收：`Phase2-验收报告-20261126.md`
- 评估：`Phase2B-评估方案-20261123.md` §九（口径、穷举标注、容量 A/B）
- 决策：`决策记录.md`
- 标注标准：`标注手册-v1-20261125.md`
- 接入新模型：`Provider-接入规范.md`

> **隐私**：真实语料（`real/`）、运行数据库（`data/`）、模型原始输出（`eval/*_raw.jsonl`）
> **不进入本仓库**。仓库里只有合成评估集与代码。

---

## 这是什么

**一个只记录、不解释的经历记录系统。**

Phase 1 的唯一职责：把原始经历**原样、不可改**地记下来，并保证后续阶段能可靠地引用它们。

它**刻意不做**任何有"认知"色彩的事：

|不做|原因|
|-|-|
|语义分析 / 摘要|那是 Phase 2|
|自动关联 / 向量检索|那是 Phase 3|
|记忆整合 / 遗忘|那是 Phase 4|
|信念修正 / 认知状态|那是 Phase 5–6|
|自我模型 / 持续学习|那是 Phase 7|

> **Phase 1 的价值不在"功能"，在"契约"。**
> 它越无聊，后面的阶段越干净。这七个契约只要破一个，后面全是脏数据。

---

## 三条架构契约

### 契约 1 — 经历身份永久不可变

每条原始经历分配一个 **UUID v4**，写入后永不改变，作为全系统引用该经历的统一标识。
未来的解释层、关联、信念都必须通过这个 ID 指向原始经历，**不得覆盖原始经历**。

### 契约 2 — 排序与分页确定性

`id`（UUID，永久身份）与 `sequence`（内部写入序号）**分离**：

|字段|含义|生成方|
|-|-|-|
|`id`|永久 UUID 身份|服务端，一次生成永不改|
|`sequence`|内部写入序号，`INTEGER PRIMARY KEY AUTOINCREMENT`|SQLite|
|`recorded_at`|系统实际记录时间|**服务端生成，客户端不可指定**|
|`occurred_at`|经历实际发生时间（可选）|客户端可传入，**必须带时区**|

列表按 `sequence DESC` 排序，使用 **Keyset Cursor 分页**（不用 offset），返回 `next_cursor`。

### 契约 3 — Phase 1 功能边界

纯粹的原始经历记录系统。不具备理解、语义分析、自动关联、摘要生成、重要性判断、反思、信念修正、认知状态更新。

---

## 七条验收要求与对应的测试

|#|验收要求|实现方式|测试|
|-|-|-|-|
|①|经历 ID 永久稳定，可被后续模块引用|UUID v4 + `id` 唯一约束|`test_uuid_stable_after_restart`、`test_content_sha256_matches_content`|
|②|原始经历保存后不可被普通业务接口修改|无 PUT/PATCH/DELETE 端点；仓储层不导出修改方法|`test_modification_endpoints_forbidden`、`test_repository_exposes_no_update_or_delete`、`test_repository_contains_no_write_sql_besides_insert`|
|③|时间排序和 Cursor 分页具有确定性|`ORDER BY sequence DESC` + 键集游标|`test_order_deterministic_same_millisecond`、`test_list_sorted_desc_by_sequence`、`test_cursor_is_opaque_and_stable`|
|④|新记录写入不导致分页重复或遗漏|游标用 `sequence <` 而非 offset|`test_cursor_no_dup_no_miss`、`test_insert_during_pagination`|
|⑤|原始经历与衍生数据架构独立|只两张表；`experiences` 无任何衍生列|`test_schema_has_only_allowed_tables`、`test_schema_has_no_cognitive_columns`|
|⑥|库中不存在未经批准的自动解释/关联/认知数据|表集合恰好为 `{experiences, schema_version}`|`test_schema_has_only_allowed_tables`、`test_no_cognitive_endpoints`、`test_empty_database_has_no_derived_data`|
|⑦|重启后数据及身份标识不变|SQLite WAL + AUTOINCREMENT|`test_persist_after_restart`、`test_uuid_stable_after_restart`、`test_restart_persistence_across_connections`|

> **验收 ⑤⑥ 的验证思路**：用 `sqlite_master` 断言用户表集合**恰好等于** `{experiences, schema_version}`。
> 这样**新增一张表就构成一次契约变更，必须显式批准** —— 契约不会在无人察觉时被稀释。

---

## 目录结构

```
D:\LivingMemory\
├── run.py                     # 启动入口（把 src 加入 sys.path）
├── pyproject.toml
├── requirements.txt
├── scripts/
│   └── scale_test.py          # 规模测试（默认 5000 条，可传参）
├── docs/                      # 本项目文档
│   ├── README.md              # 就是本文件
│   └── 运行说明.md
├── src/yisheng/               # 包名：忆生
│   ├── config.py              # 唯一配置来源（路径/上限/端口/版本）
│   ├── main.py                # FastAPI 装配
│   ├── errors.py              # 统一错误模型
│   ├── db/
│   │   ├── connection.py      # WAL / foreign_keys / busy_timeout
│   │   ├── schema.sql         # 建表 DDL
│   │   ├── migrate.py         # 结构版本与迁移（**零内联 SQL**）
│   │   └── repository.py      # ★ 全包唯一允许出现 SQL 的地方
│   ├── models/experience.py   # Pydantic 请求/响应模型
│   ├── services/experience_service.py  # 业务逻辑 + 游标编解码
│   └── api/
│       ├── deps.py            # 依赖注入（每请求一个连接）
│       └── routes.py          # 4 个端点
├── tests/                     # 77 项测试
│   ├── conftest.py
│   ├── test_observe.py        # 功能
│   ├── test_validation.py     # 边界与输入验证
│   ├── test_persistence.py    # 并发与持久化
│   └── test_schema_contract.py# 契约 ①–⑦ + 静态结构断言
└── data/                      # yisheng.db 生成于此（gitignore）
```

**模块边界铁律**：`repository.py` 之外**不允许出现 SQL 语句**（`SELECT` / `INSERT` / `UPDATE` / `DELETE` / DDL）。
由 `test_sql_only_in_repository_module` 静态扫描全包来保证 —— 这是一条能被机器证明的规则，不是自觉。

> 精确界定：连接层 `connection.py` 仍有 `PRAGMA`（`journal_mode` / `foreign_keys` / `busy_timeout` / 可写性探测），
> 那是**连接与存储配置**，不涉及任何经历数据的读写，因此不在上述禁令范围内。
> 禁令针对的是「业务数据的 SQL 散落在业务代码里」。

---

## API（4 个端点，全部监听 127.0.0.1）

### `POST /observe` — 记录一条经历

```json
{
  "content": "必填，1..100,000 字符（按字符数，非字节）",
  "source": "可选，≤200",
  "context": "可选，≤2000",
  "outcome": "可选，≤2000",
  "occurred_at": "可选，ISO8601，必须带时区",
  "metadata": { "任意 JSON 对象，可选" }
}
```

响应 `201`：

```json
{
  "id": "d390a111-e8fe-4819-ad96-cc524fcf2273",
  "sequence": 1,
  "recorded_at": "2026-11-07T13:17:05.403612+00:00",
  "occurred_at": null
}
```

> 不返回完整记录 —— 写入路径保持轻量，读走 GET。

### `GET /experiences?limit=20&cursor=<opaque>`

```json
{
  "items": [ { 完整经历对象 } ],
  "next_cursor": "opaque-string-or-null",
  "has_more": false
}
```

* 排序：`ORDER BY sequence DESC`
* `limit`：默认 20，范围 1..100
* `cursor`：**不透明字符串**（内部是 base64 的 `s:<sequence>`），客户端不得解析
* 列表返回**完整 content**（第 86 轮决定：100KB 下不做摘要）

### `GET /experiences/{id}`

* `200` 完整对象
* `404` 不存在
* `400` id 不是合法 UUID

### `GET /health`

```json
{ "status": "ok", "schema_version": 1, "db_path": "...", "db_writable": true }
```

### Phase 2 新增（4 条，同样只监听 127.0.0.1）

```
POST /interpretations                        # 生成一个解释版本（rule / manual / llm）
GET  /interpretations/{id}                   # 取某一条解释（含 generator_meta）
GET  /experiences/{id}/interpretation         # 取"当前解释"（无则 404）
GET  /experiences/{id}/interpretations        # 列出全部版本（新→旧，键集分页）
```

解释**只能追加**，没有任何修改/删除端点；`stale`/`is_current` 都是派生值，不落库。
详见 `Phase2-实现说明.md`。

### 明确不实现

```
❌ DELETE /experiences/{id}      → 405
❌ PUT / PATCH /experiences/{id} → 405
❌ 任何搜索、语义查询、关联接口
❌ 任何 summarization / reflection / belief 端点
```

---

## 关键设计决定（及理由）

|决定|理由|
|-|-|
|`sequence` 用 `INTEGER PRIMARY KEY AUTOINCREMENT`|SQLite 中**唯一**能保证"单调递增、绝不复用、回滚也不回退"的机制。手写 `MAX(seq)+1` 在并发和回滚时会出错。|
|`id` 与 `sequence` 分离|`id` 是对外永久身份；`sequence` 是内部排序/分页基准。两者职责不同，不能合并。|
|`recorded_at` 服务端生成|否则"发生时间"会被伪造成"记录时间"。客户端即使传 `recorded_at` 也会被 `extra="forbid"` 直接拒绝。|
|游标 base64 编码且不透明|客户端不得依赖内部格式，未来换实现不构成破坏性变更。|
|多取 1 条判断 `has_more`|避免额外 `COUNT(*)` 查询。|
|`metadata` 只当字符串存，不解析不索引|一旦解析，就引入了"什么算合法 metadata"的判断 —— **那是认知功能的开始**。|
|`content_sha256` 存哈希|防篡改证据，配合 append-only 使用。|
|`content` 上限 100,000 **字符**（非字节）|第 86 轮决定。按字符算，中文和英文的"条数"可比。|
|测试用真实文件库，不用内存库|WAL 是文件库的持久属性；内存库上 `PRAGMA journal_mode=WAL` 会退化成 `memory`，会让 WAL 契约测试变成假绿。|

---

## 与原始方案的差异（诚实记录）

|项|原方案|实际实现|原因|
|-|-|-|-|
|表集合断言|计划用 `PRAGMA table_list`|改用 `sqlite_master`（排除 `sqlite_%`）|`PRAGMA table_list` 会额外列出 `sqlite_schema`、`sqlite_temp_schema` 等内部表，无法直接做"集合恰好等于"的断言。语义上 `sqlite_master` 更精确。已在 `test_schema_has_only_allowed_tables` 的 docstring 里写明。|
|项目根目录|方案写 `D:\LivingMemory\`|相同（`src/yisheng/`、`data/`、`tests/` 都在根下）|与方案一致。唯一补充：方案未预见本机根目录还要存放会话归档（`00_`–`05_`），因此项目文档放在 `docs/`，**没有覆盖根目录原有的归档 `README.md`**。|
|测试文件划分|方案列了 6 个测试文件|收敛为 4 个（契约测试合并了 pagination）|覆盖范围完全等价，减少文件碎片。对照见上表。|
|`content` 上限|方案曾提 1 MiB|100,000 字符|第 86 轮用户决定改回。|
|"SQL 只在 repository.py"|方案把这当约定|**改成事实**，并加静态测试|独立复测指出 migrate.py 仍含内联 SQL，该断言当时不成立。已把所有 SQL 收进仓储层，让这条规则可被机器证明（`PRAGMA` 连接配置除外，见目录结构后的说明）。|
|`db_writable` 检测|计划用 `PRAGMA user_version` 读一下|事务内真实写入 + 回滚|复测指出读操作无法证明可写性；实测 `BEGIN IMMEDIATE` 在 WAL 只读连接上也不报错，故必须真写。|

---

## 已验证 / 未验证（严格区分）

### ✅ 已实现

* 全部 4 个端点、Schema、迁移、仓储层、服务层、错误处理
* `run.py` 启动器（含非回环地址的主动拒绝）

### ✅ 已测试（77 项全部通过）

```
77 passed
```

|文件|覆盖|数量|
|-|-|-|
|`test_observe.py`|基本写入与查询|11|
|`test_validation.py`|边界与输入验证 + limit 单点校验|26|
|`test_persistence.py`|并发写、WAL、可写性探测、重启持久化|7|
|`test_schema_contract.py`|**七条验收契约** + 静态结构断言|33|

**测试数量变化是复测的结果，不是凑数：**

|版本|数量|触发原因|
|-|-|-|
|初版|69|——|
|+3|72|复测指出「SQL 只在 `repository.py`」不成立 → 重构 + 3 条静态契约测试|
|+5|77|复测指出 `db_writable` 检测不可靠、`limit` 校验重复且可能 500 → 修复 + 5 条回归/静态测试|

### ✅ 本机真实 runs（不只是单元测试）

* `uvicorn` 真实启动于 `127.0.0.1:8010`
* 用 Node `fetch` 走真实 HTTP：`health`/`observe`/`get`/`list`/`delete(405)`/`bad uuid(400)`/`openapi` 全部符合预期
* `netstat` 确认监听项为 `127.0.0.1:8010`，**未绑定 0.0.0.0**
* **关掉进程 → 重新启动 → 按原 UUID 取回同一条记录**，`sequence`、`id`、`content` 均未变

### ✅ 规模测试（更大数据量，`scripts/scale_test.py`）

单元测试只用几十条数据。为验证契约在真实体量下不退化，另做了两轮规模测试（各自独立数据库，不碰 `data/yisheng.db`）：

|指标|5,000 条|20,000 条|
|-|-|-|
|写入速率|2,746 条/秒|1,278 条/秒|
|全量翻页页数（limit=97）|52 页|207 页|
|翻页总耗时|0.05 s|0.69 s|
|单页延迟（中位 / 最大）|0.84 ms / 1.99 ms|2.78 ms / 9.50 ms|
|条数正确（无遗漏）|✅|✅|
|无重复|✅|✅|
|严格按 `sequence` 降序|✅|✅|
|翻页中途插入 500 条：无重叠|✅|✅|
|新记录未混入旧区间|✅|✅|
|100,000 字符记录 × 20 条：读回长度正确|✅|✅|
|抽样 500 条 `content_sha256` 一致|✅|✅|
|表集合恰为 `{experiences, schema_version}`|✅|✅|

**结论：** 契约 ③（排序确定性）与契约 ④（翻页不重不漏）在 20,000 条、207 页、且翻页中途插入 500 条的情况下依然成立。
单页延迟随数据量近似对数增长（0.84 ms → 2.78 ms），符合 `sequence` 索引下 Keyset 分页的预期。

> 注意：列表返回**完整 content** 是第 86 轮的决定。因此当一页里全是 100,000 字符的大记录时，单页响应可达 2,000,000 字符（实测 43–53 ms）。这是已知的、被接受的行为，不是缺陷。

### ✅ 更大参数量模型独立复测

为防止「作者自测自己」形成盲区，邀请了**独立的大参数量模型**对实现做对抗性复测。复测者不知道本文档此前写了什么，任务是**尽力找出违反契约之处**。

#### 参测模型与可用性

|模型|参数量档位|路由状态|是否完成复测|
|-|-|-|-|
|**Qwen3.8 Max**|Max 级|✅ 可用|✅ **完成**（本节的结论来源）|
|**GLM-5.3**|完整版（非 flash）|✅ 可用|❌ 长任务运行中断（短探测可通）|
|**DeepSeek-V4-Pro**|Pro 级|❌ **路由故障**（短探测也失败，与 effort 设置无关）|❌ 未能启动|

> 诚实记录：**三个候选里只有 Qwen3.8 Max 跑完了复测。**
> V4-Pro 的路由在本会话中不可用（两次探针均 `subagent run failed`），GLM-5.3 在长代理任务中提前中断。
> 因此下面不代表多模型共识，而是**同一个外部模型的两轮独立复测**。

#### 两轮复测的结果

||第一轮（体检式）|第二轮（对抗式，更严）|
|-|-|-|
|结论|**通过** —— 没找到违反契约的证据|**有条件通过** —— 契约全符合，但发现 3 处实现缺陷|
|自建检查点|40 个，40/40|30+ 项攻击角度逐一实测|
|当时 pytest|69 passed|72 passed|
|有无产出修改|有（SQL 位置问题）|有（3 处缺陷 + 文档偏差）|

**第一轮覆盖的攻击角度（20 个）**：`recorded_at` 注入、`occurred_at` 四种时区变体（无时区/`Z`/`+08:00`/非法）、
`limit` 边界（0 / -1 / 1 / 100 / 101）、空库翻页、仅 1 条时 `has_more`、游标伪造、游标重复使用、
翻页中途插入、相邻页 ID 交集、`content` 上限（100,000 / 100,001）、`metadata` 嵌套透传、
`sqlite_master` 表集合、触发器/视图、OpenAPI 路径集合、重启后 ID 稳定性、UUID 版本。
七条验收逐条给出实测证据，全部符合。

**第二轮额外做的**：20 线程 × 10 条并发 UUID 唯一性（200 条全唯一）、同毫秒 50 条写入排序稳定性、
超范围游标 `s:99999`、非法输入（`null`/`int`/`array` 作 content，`string`/`array` 作 metadata）不产生 500、
错误响应格式统一性、`repository.py` 是否存在 SQL 注入风险。

复现材料：`.audit_qwen/adversarial_audit.py`、`.audit_qwen/audit_report.md`

#### 复测让我改掉的 4 个真问题

**① SQL 位置声明不成立**（第一轮标记，第二轮复核）

`migrate.py` 里有内联 SQL（`SELECT ... FROM schema_version`、`INSERT INTO schema_version`），
而文档写的是「`repository.py` 之外**不允许出现 SQL**」——无条件的措辞，所以这句当时不成立。
（第一轮复测自己把它判为"误报"，理由是它属基础设施层。**我不接受这个豁免**：文档没写例外。）

→ 已把 `schema_version` 的读写与 `sqlite_master` 查询全部移入 `repository.py`；
`migrate.py` 现在零内联 SQL；新增静态测试锁死。

**② `db_writable` 检测不可靠**（第二轮，`[次要]`，但它是对的）

原实现用 `conn.execute("PRAGMA user_version")` 判断可写——**那是读操作，只读库上也会成功**，永远返回 true。

我第一版"修法"用 `BEGIN IMMEDIATE`，实测发现**在 WAL 只读连接上也不报错**，同样不可靠。
最终实现：在事务里做一次**真实写入**（`PRAGMA user_version = 当前值+1`）再 `ROLLBACK`。

实测验证：

```
只读连接 probe_writable = False
可写连接 probe_writable = True | user_version: 0   ← 回滚后完全恢复，未留痕迹
```

并确认真实写入后用 `ROLLBACK` **不消耗 `sequence`**（下一条真实记录仍是 `sequence=1`）。

**③ `limit` 校验重复，且服务层会冒 500**（第二轮，`[建议]`）

路由层与服务层各做一次范围检查；若路由那处被移除，服务层的 `ValueError` 没有处理器，会变成 **500** 而非 422。

→ 校验收敛到服务层单点（`validate_limit`），抛带全局处理器的 `InvalidLimitError` → **422**；
新增静态测试 `test_limit_validation_has_single_source` 确保范围比较只出现在一处。

**④ 装饰器 `status_code=405` 冗余**（第二轮，`[建议]`）

`@router.delete(..., status_code=405)` 设的是**成功**响应码，而函数体永远 raise，该参数从不生效。
→ 已移除。

> 结论：**复测没有推翻任何一条架构契约，但推翻了一句文档措辞和 3 处实现细节。**
> 这比"复测通过"本身更有价值——尤其是 ②，它证明**作者自测容易把"读成功"当成"写成功"**。

#### 复测中它说错的两处（我逐条核实并纠正）

|它的说法|实测事实|
|-|-|
|「现有 pytest 套件 **73** 条测试全部通过」|复测当时是 **69**（第二轮读到 72）。它的 73 与任何时点都对不上。|
|「SQLite WAL 模式下的读一致性（当前使用**默认 journal 模式**）」|**错。** `PRAGMA journal_mode` 实测返回 `wal`，且这是**库的持久属性**——直接用裸 `sqlite3.connect()` 也是 `wal`。它的观察应来自自己某次未经 `connect()` 封装的连接。|

#### 复测未覆盖、但本项目另行覆盖的部分

|它列入"未覆盖"|本项目的覆盖|
|-|-|
|并发写入下序列号单调性|`test_concurrent_writes_no_duplicate_sequence`：10 线程 × 5 条，无重复无空洞；复测自己也做了 20 线程 × 10 条 UUID 唯一性|
|真实 TCP 层 HTTP 行为（它用 ASGI TestClient）|实机 `uvicorn` + Node `fetch` 走真实 socket，见「本机真实 runs」|
|大库性能|20,000 条 / 207 页规模测试，见上|

### ⚠️ 未验证（必须由那台目标机器确认）

|项|为什么没验证|
|-|-|
|目标机 Windows 路径 `D:\LivingMemory\` 的行为|本机是同一台机器，路径不同（本机项目就在 `D:\LivingMemory\`，已验证；但目标机环境描述与实测不符，见下）|
|Python 3.11/3.12 **完整版**|本机用的是 3.12.8 **embeddable** 版，可能缺标准库模块|
|完整 venv 部署流程|本机未建 venv（直接用 embeddable 解释器）|
|长时间运行 / 百万级数据|已测到 20,000 条；未做百万级与长时运行|
|极端时间值（公元 1 年、9999 年）的存储与排序|复测建议补测，尚未做|
|超长 `metadata`（>1MB）的存储与内存影响|复测建议补测，尚未做|
|多模型复测共识|只有 Qwen3.8 Max 跑完；GLM-5.3 中断、V4-Pro 路由故障|
|目标机硬件（i9-13900HX / RTX 4060 / 48GB）|本机实测为 16 核 / 32GB，**与总纲描述不符**|

> **"在本机通过"不等于"在目标机通过"。**
> 但 SQLite 与 FastAPI 的核心行为是平台无关的，预期差异很小。
> 真正的验证者是在目标机上跑完测试的人。

---

## 下一步

Phase 1 的四项收尾（目标机部署、环境核对、极端时间与超大 metadata 补测、契约全通过后才进 Phase 2）
**均已完成**：Phase 1 于 2026-11-23 经终审冻结；Phase 2 已于 2026-11-26 完成实现与评估。

当前待办（见 `Phase2-验收报告-20261126.md` §八）：

1. Phase 2 正式签署；
2. 召回 29.9% → 继续提升（容量已定案；长文需换更大窗口或分段）；
3. 穷举样本从 6 篇扩到 10 篇左右（最好换作者/文体，检验泛化）；
4. 接入第二个 Provider；
5. Phase 3（检索 / 回顾）的契约提案。

---

## 一句话

**Phase 1 不聪明。它的价值在于：三个月后，那些原始经历还在那里，一条没变，ID 一个没错。**


