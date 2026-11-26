# 忆生 · Phase 2 — 实现说明（Experience Interpretation）

> **状态**：**已实现 / 已测试（387 项全绿）/ 真实 HTTP 已验证 / 已通过 2A 对抗性审查（2026-11-23）/ schema v3 已落地（2026-11-23）/ LLM 已接入并完成真实语料评估（2026-11-26）**
>
> **读法**：§一–§十一 记录 **2026-11-23** 的状态；**§十二** 是 11-26 的演进（引文修复、分级保真、时间解析、可插拔 Provider）。数字以 §十二 为准。
> 实现时间：2026-11-20
> 依据：`Phase2-契约提案-v1-待批准.md`（已按「按建议」批准：D1=A / D2=A / D3=1 / D4=A / D5=A）
> 本机环境：见 `环境适配记录-本机.md`（i9-13900HX / RTX 4060 / 47.69 GiB / Python 3.12.8）

---

## 一、最终形态（一句话）

**原始经历不可改（Phase 1 保证）；解释也只追加、不覆盖；"当前解释"是一个有历史的指针，
而不是一个会被改写的字段。**

---

## 二、批准的决定如何落地

| 决定 | 选择 | 实现方式 |
|---|---|---|
| D1 生成器 | **rule + manual，不接 LLM** | `interpretation_service.rule_interpret()` 纯函数；`generator_kind ∈ {rule, manual}` |
| D2 内容形态 | **结构化 JSON + 人读字段** | `{summary, summary_truncated, tags[], entities[], dates[], affect, rule}`，`sort_keys` 序列化保证字节稳定 |
| D3 当前解释数量 | **恰好 1 个** | `interpretation_heads` 最新一行；测试断言每经历 1 个当前 |
| D4 触发方式 | **只有显式 POST** | 没有任何后台/自动解释；写入经历不会产生解释 |
| D5 废止端点 | **不加** | 只有 `POST`；旧版本自动变 `superseded`（派生） |

---

## 三、与提案的两处偏离（都朝「更不可变」的方向）

批准的是**契约**，下面两处是数据模型的实现选择，动机都是「让 UPDATE 在全库绝迹」：

### 1. 没有 `status` 列，三个状态全部**派生**

| 状态 | 派生规则 | 为什么不用列 |
|---|---|---|
| `is_current` | 它是否是该经历最新 head 指向的解释 | 存列则换 head 时必须 UPDATE |
| `superseded` | 不是最新 head | 同上 |
| `stale` | `experience_sha256` ≠ 原文当前 `content_sha256` | 存列则原文一变就要 UPDATE 全部受影响行 |

派生还有个额外好处：**它们永远不会过期**。存成列反而会出现"状态字段说 active，但原文其实已经变了"。

### 2. `interpretation_heads` 是指针**历史**，不是一行可改的指针

提案里它是 `experience_id PRIMARY KEY` + 改字段。实现改成追加日志：

```
interpretation_heads(sequence PK AUTOINCREMENT, experience_id, interpretation_id UNIQUE, set_at)
```

- 当前 head = 该经历 `sequence` 最大的一行 → **不需要 UPDATE**
- 换来"换过几次、每次指向谁"的完整留痕（测试 `test_every_interpretation_is_a_row` 断言指针历史长度 = 版本数）
- `UNIQUE(interpretation_id)` 保证一条解释最多当过一次 head

> 代价：每次换 head 多一行。这个代价换的是「全库零 UPDATE」，我认为值得。
> 静态测试 `test_repository_sql_has_no_update_or_delete` 现在**真正**能证明这一点
> （Phase 1 的同名测试会剥掉三引号块，因此看不到 SQL 字符串内部）。

---

## 四、数据模型（schema_version 2）

```sql
interpretations(
    sequence PK AUTOINCREMENT,
    id TEXT UNIQUE, experience_id → experiences(id),
    experience_sha256,                 -- 生成时看到的原文哈希
    content, content_sha256,
    generator_kind, generator_version, generator_params,
    recorded_at
)
interpretation_heads(
    sequence PK AUTOINCREMENT,
    experience_id → experiences(id),
    interpretation_id UNIQUE → interpretations(id),
    set_at
)
```

表集合恰好 `{experiences, schema_version, interpretations, interpretation_heads}`（契约测试断言）。

---

## 五、端点（8 条 = Phase 1 四条 + Phase 2 四条）

| 方法 | 路径 | 语义 |
|---|---|---|
| `POST` | `/interpretations` | 生成一个新版本并设为当前；`{experience_id, generator_kind, content?, generator_params?}` |
| `GET` | `/interpretations/{id}` | 一条解释（含 `stale` / `is_current` / `superseded_by`） |
| `GET` | `/experiences/{id}/interpretation` | 该经历**当前**的解释（无 → 404） |
| `GET` | `/experiences/{id}/interpretations` | 该经历的全部解释历史（keyset 分页） |

**仍然不存在**：`PUT/PATCH/DELETE`（405）、搜索 / 关联 / 整合 / 信念 / 向量（405 或 404）。
`GET /health` 的 `schema_version` 现在是 `2`。

---

## 六、七条验收 → 对应测试

| # | 要求 | 测试 |
|---|---|---|
| ① | 原始经历零改动 | `test_experiences_untouched_by_interpretation`、`test_phase2_code_never_writes_experiences`（静态） |
| ② | 解释写入后不可修改 | `test_interpretation_modification_forbidden`（PUT/PATCH/DELETE → 405）、`test_earlier_version_byte_identical_after_new_version` |
| ③ | 版本追加而非覆盖 | `test_new_interpretation_supersedes_but_keeps_history`、`test_every_interpretation_is_a_row` |
| ④ | 溯源可验证 | `test_provenance_records_experience_hash`、`test_stale_detected_after_experience_content_changes`、`test_generate_refuses_tampered_experience` |
| ⑤ | 边界不越界 | `test_table_set_is_exactly_four`、`test_no_cognitive_endpoints`（8 条路径断言）、`test_repository_sql_has_no_update_or_delete` |
| ⑥ | 生成器可复现 | `test_rule_generator_is_deterministic`、`test_rule_generator_differs_for_different_input`、`test_rule_generator_payload_shape` |
| ⑦ | 重启后不变 | `test_persist_after_restart`（新应用实例：历史、head、原文都在） |

**迁移证据**：`tests/test_phase2_migration.py` 手工建一个真正的 v1 库（Phase 1 原始 DDL），
跑迁移后断言 **`experiences` 逐行哈希完全不变**、表集合变为 4 张、新表可写、重复迁移幂等、拒绝降级。

---

## 七、本机验证结果（2026-11-20）

| 验证 | 结果 |
|---|---|
| `pytest` | **218 passed**（Phase 1 的 178 项全部保持通过 + Phase 2 新增 40 项） |
| `scripts/acceptance_check.py`（Phase 1 的 15 项） | **通过 15，失败 0** |
| `scripts/verify_all.py --no-tests` | **通过 69，失败 1（环境性），跳过 2** |
| 其中 Phase 2 的真实 HTTP 检查 | 建解释 → 当前解释 → 追加版本 → 历史 2 条且当前最新 → 旧版本可读且被取代 → PUT 405 **全部通过** |

> 那 1 个失败仍是环境性的：`0.0.0.0:8000` 被本机一个无关进程（PID 6672）占用，
> 而脚本的前提是"默认端口必须空闲"。与 Phase 2 无关。

---

## 八、复现

```powershell
$env:PYTHONPATH = 'D:\LivingMemory\.tooling\site'   # 仅本会话沙箱需要
cd D:\LivingMemory
$py = 'D:\LivingMemory\.venv\Scripts\python.exe'

$py -m pytest -q                                   # 期望 218 passed
$py scripts\acceptance_check.py                     # 期望 通过 15，失败 0
$py scripts\verify_all.py                           # 期望 通过 69，失败 1（0.0.0.0:8000 占用）
```

手工看一条解释：

```powershell
$py run.py                     # 另开窗口
curl.exe -s -X POST http://127.0.0.1:8000/observe -H "Content-Type: application/json" `
  -d '{\"content\":\"2026-11-20 想起鲸歌 #记忆\"}'
# 用返回的 id：
curl.exe -s -X POST http://127.0.0.1:8000/interpretations -H "Content-Type: application/json" `
  -d '{\"experience_id\":\"<上面的 id>\"}'
curl.exe -s http://127.0.0.1:8000/experiences/<上面的 id>/interpretation
```

---

## 九、明确没有做的事（边界，别误读）

| 没做 | 属哪个阶段 |
|---|---|
| 跨经历关联、相似检索、向量索引 | Phase 3 |
| 整合、遗忘、重要度衰减 | Phase 4 |
| 信念修正、认知状态 | Phase 5–6 |
| 自我模型、持续学习 | Phase 7 |
| LLM 生成解释（D1 选了 rule+manual） | 未批准 |
| 自动/后台解释（D4 选了显式 POST） | 未批准 |

**Phase 2 也不声称"解释了就是对的"。** 它只保证：每条解释都指向一版确定的原文、
都被原样留下、都能看出是否已经过期。

---

## 十、2026-11-23 加固（2A 对抗性审查的产物）

> 完整审查记录见 `Phase2A-审查报告-20261123.md`。这里只记实现层的变化。

### 10.1 读路径现在也校验完整性（原先遗漏）

Phase 1 对 `experiences` 一直是**读也验哈希**（`verify_row_integrity`），
但 Phase 2 最初只在**写入**时校验，读路径没有 —— 于是被直接篡改的解释会被原样 200 返回。
这是本项目自己规则的一个漏洞，已修：

- 新增 `interpretation_service.verify_interpretation_integrity()`；
- 在 **单条读取**、**当前解释**、**历史列表** 三处调用；
- 命中不一致 → 500 `data_integrity_error`，**不回显被篡改的内容**。

### 10.2 「head 指向别的经历的解释」——服务层兜住，DB 约束待 v3

数据库只对 `interpretation_heads` 与 `interpretations` 各自做了单列外键，
**没有**保证"head 的 experience_id 必须等于那条解释的 experience_id"。
外部直接写库可以构造"经历 A 的当前解释其实是 B 的解释"。

现状：

| 层 | 是否拦住 | 说明 |
|---|---|---|
| 数据库 | ❌ | 需要复合外键：`interpretations UNIQUE(experience_id, id)` + `interpretation_heads (experience_id, interpretation_id) REFERENCES interpretations(experience_id, id)` |
| 服务层 | ✅ | 新增 `_assert_head_belongs_to()`，读当前解释时校验，不一致 → 500 |

**这条列入 schema v3 迁移计划**（与 LLM 的 `generator_kind` 变更合并做一次表重建）。

### 10.3 写入路径收进单事务

`create_interpretation` 的"读原文 + 校验哈希 + 生成 + 写解释 + 写指针"现在**全部在同一事务内**。
原先"读原文"在事务外，理论上存在"读到旧原文、事务开始前原文被外部改写"的窗口。

### 10.4 `generator_params` 归一化

空字符串与不传参数现在都落 `"{}"`，避免出现 `""` 与 `"{}"` 两种"没有参数"。

### 10.5 新增回归测试（4 项）

| 测试 | 锁住什么 |
|---|---|
| `test_tampered_interpretation_rejected_on_read` | 篡改解释内容 → 三种读路径都 500 |
| `test_head_pointing_to_other_experience_rejected` | 跨经历 head → 读当前解释 500 |
| `test_empty_generator_params_normalized_to_empty_object` | 空串 → `"{}"` |
| `test_concurrent_interpretations_do_not_lose_versions` | 10 线程并发不丢版本、head 数 == 版本数 |

---

## 十一、schema v3（2026-11-23 落地）

> 批准依据：`Phase2B-契约变更申请-20261123.md`（C1/C2/C3 全部批准）、
> `Phase2B-schema-v3-迁移方案-20261123.md`（方案批准、C1 随本次一起做）。
> 迁移脚本：`src/yisheng/db/migrations/0003_interpretations_llm_and_fk.sql`

### 11.1 变了什么

| 项 | v2 | v3 |
|---|---|---|
| `generator_kind` 的 CHECK | `('rule','manual')` | `('rule','manual','llm')` |
| `interpretations` 新增列 | —— | `generator_meta TEXT NOT NULL DEFAULT '{}'`（**服务端**写的溯源） |
| 新增约束 | —— | `UNIQUE (experience_id, id)` |
| `interpretation_heads` 外键 | 单列 `REFERENCES interpretations(id)` | **复合**：`(experience_id, interpretation_id) → interpretations(experience_id, id)` |
| 表数量 | 4 | **4（不变）** |
| 端点数量 | 8 | **8（不变）** |

### 11.2 为什么必须重建表

SQLite 不能 `ALTER` 一个 `CHECK`，也不能把单列外键改成复合外键。
所以 v2 → v3 走官方推荐的重建流程（关外键 → BEGIN → 建新表 → 拷数据 → 删旧表 → 改名 → 建索引 → COMMIT）。

**注意分版本行为**：`v0`/`v1` 可以直接一步建到 v3（新表本来就是目标形状）；
**`v2` 必须走重建脚本**（`CREATE TABLE IF NOT EXISTS` 不会修改已存在的表）。

### 11.3 回滚与保护

- 迁移前自动复制 `<db>.pre-v3`（用 SQLite backup API，含 WAL 中已提交内容）；
- 迁移后立刻校验：`integrity_check`、`PRAGMA foreign_key_check`、
  三张表逐行摘要（`experiences` 含 content 原文）、`sqlite_sequence` 高水位；
- 任一校验失败 → 抛错并提示用 `.pre-v3` 恢复（**重建一旦提交无法回退，备份是唯一回滚路径**）。

### 11.4 真实库实测（2026-11-23）

真实 `data/yisheng.db`（v2，5 条经历、0 条解释）升级到 v3：**18/18 检查通过**——
版本 3、表仍 4 张、`experiences` 逐行摘要不变、`integrity_check=ok`、外键无违规、
CHECK 已含 `llm`、复合外键存在、`generator_meta` 列存在、备份 57,344 字节已生成。

### 11.5 `llm` 现在的行为：503，而不是默默降级

v3 允许 `generator_kind='llm'`，但**本地模型的 Provider 还没接**（权重未下载）。
所以现在请求 `llm` 会明确返回：

```
503  {"error": "model_unavailable", "detail": "本地模型尚未接入：当前未配置 LLM Provider。…"}
```

**不偷偷退化成 rule** —— 那会让 `llm` 这个标签变成谎话。
并且契约保证：返回 503 时**库里没有写入任何东西**（有测试 `<kind=llm> 之后历史条数不变`）。

### 11.6 新增/修改的测试

| 测试 | 内容 |
|---|---|
| `test_v1_upgrades_straight_to_v3` | v1 一步到 v3，经历逐行不变 |
| `test_v2_to_v3_preserves_every_row` | v2 重建后三张表逐行摘要不变 |
| `test_v2_to_v3_backfills_generator_meta` | 旧行 `generator_meta='{}'` |
| `test_v2_to_v3_allows_llm_kind` | CHECK 真的接受 `llm` |
| `test_v2_to_v3_enforces_cross_experience_head` | 复合外键在 **DB 层**拒绝跨经历指针（C2 的正式修复） |
| `test_v2_to_v3_does_not_reuse_sequence` | 重建后序号不复用 |
| `test_v2_to_v3_writes_a_pre_migration_backup` | 回滚副本存在 |
| `test_head_cannot_point_across_experiences` | API 层同样不可构造 |
| `test_service_still_guards_cross_experience_head` | 服务层兜底校验保留（纵深防御） |
| `test_llm_kind_is_accepted_but_reports_model_unavailable` | `llm` → 503 且不写入 |
| `test_llm_rejects_foreign_content` | `llm` 不接受调用方正文 |
---

## 十二、2026-11-26 演进（§一–§十一 之后新增）

四个机制，都围绕同一件事：**让"解释"能容忍记忆式的模糊，但不允许造假**。

### 12.1 相对时间与季节：服务端确定性解析（D-004）

`src/yisheng/llm/time_resolver.py` —— 模型只负责把时间说法原样抄进 `time.raw`，
解析由服务端做（模型算日期不可靠）：

| 说法 | 结果 |
|---|---|
| 上周三 / 这周三 / 周三 | 以 `recorded_at` 为锚点算出具体日期，`precision="day"` |
| 上个月 / 去年 / 今年 | 对应区间的起止，`precision="month"/"year"` |
| 2019 年夏天 | 按**节气**取区间（立夏 05-05 → 立秋前一天），`precision="season"` |
| 下午三点 / 某天 | `resolved=null`（推不出就不编） |

`time` 新增可选字段 `precision` 与 `range`，旧内容仍然有效。

### 12.2 引文边缘修复（D-005）

模型给出的引文偶尔在**边缘**多/少一个标点，或带上图片标签（`后果：`）。
`_locate()` 现在按"精确 → 去首尾标点 → 去空白 → 去开头标签"逐级尝试：

- 修复后**存进库的仍是原文片段**（不是模型的字符串）；
- 命中的 evidence 带 `repaired: true` 与 `repair_rule`；
- **内部改写（改字、重复、合并换行）不修**，仍然拒绝。

### 12.3 分级保真（D-006）

`normalize_detailed()` 取代"全有或全无"：

| 档位 | 条件 | 行为 |
|---|---|---|
| verified | 全部逐字命中 | 存 |
| repaired | 仅边缘修复 | 存 |
| **degraded** | 有内容核验不了，但丢弃后剩余 ≥ 70% | **存**，丢弃问题条目 |
| rejected | 丢弃 > 30% 或结构不合规 | 500 |

`generator_meta` 新增：`fidelity` / `dropped_items` / `total_items` / `drop_ratio` / `drop_reasons`。

**不变式**：库里永远不出现无法核验的引文——问题条目整条丢弃，而不是"存着标个问号"。

### 12.4 可插拔 Provider（通用性）

`llm/provider.py` 重写为 **注册表 + 能力声明 + 出境策略**：

- `register_provider(name, factory)` 或 entry point `yisheng.llm_providers`；
- `ProviderCapabilities`：`is_local` / `max_input_chars` / `supports_json_mode` / `model_digest_kind`；
- `is_local=False` 的 Provider **默认拒绝**，须 `YISHENG_LLM_ALLOW_REMOTE=1`；
- `generator_meta` 记录 `provider_name` 与 `data_egress`；
- 输入窗口取 `min(服务端上限, capabilities.max_input_chars)`。

接入规范见 `Provider-接入规范.md`。

### 12.5 提示词与参数现状

| 项 | 值 |
|---|---|
| 提示词版本 | `interp-1/p5`（facts 12–16，D-007 定案） |
| `max_tokens` | 2048 |
| `temperature` | 0.0 |
| 输入窗口 | 2000 字（受 `-c 4096` 限制） |

### 12.6 当前数字（以此为准）

| 项 | 值 |
|---|---|
| 测试 | **387 项** |
| 真实语料（12 篇抽样 gold） | 接受率 100%、召回 51.4%、泄漏 0 |
| 真实语料（6 篇穷举 gold / 157 条） | 接受率 100%、**精确率 90.4%**、**召回 29.9%**、泄漏 0 |
| 耗时 | 10–36 s |

详见 `Phase2B-评估方案-20261123.md` §九 与 `Phase2-验收报告-20261126.md`。
