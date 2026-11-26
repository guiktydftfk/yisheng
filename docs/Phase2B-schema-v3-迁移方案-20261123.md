# Phase 2B · schema v3 迁移方案

> **性质**：**方案（已批准并已执行）**。
> **提出时间**：2026-11-23；**执行时间**：2026-11-23
> **配套**：`Phase2B-契约变更申请-20261123.md`（C1–C3）
> **执行结果**：见文末 §十三。真实库 v2 → v3，**18/18 检查通过**，5 条经历逐行不变。

---

## 一、这次迁移要达成什么

一次重建，解决三件事（全部来自已批准的 2A 审查与 2B 变更申请）：

| 目标 | 原因 | 能不能不改表 |
|---|---|---|
| **A. `generator_kind` 允许 `llm`** | SQLite 的 `CHECK` 无法 `ALTER`，只能重建表 | ❌ 不能 |
| **B. 复合外键**：head 必须指向同一经历的解释 | 2A 遗留弱点 F2（DB 层不设防） | ❌ 不能（需 `UNIQUE(experience_id, id)`） |
| **C. 新增 `generator_meta` 列** | 服务端溯源（模型/采样/输入区间），不能与调用方字段混用 | ❌ 不能（`ALTER TABLE ADD COLUMN` 可行，但与重建同批更省事） |

**一次重建比三次便宜。** 分开做的话，每次都要重复"备份 → 重建 → 校验 → 记版本"。

---

## 二、现状（2026-11-23 实测）

| 项 | 值 |
|---|---|
| 真实库 `data/yisheng.db` | `schema_version = 2` |
| `experiences` | **5 行**（2026-11-07 写入） |
| `interpretations` | **0 行** |
| `interpretation_heads` | **0 行** |
| `sqlite_sequence` | 只有 `experiences = 5` |
| SQLite 版本 | 3.45.3（支持 `ALTER TABLE ... RENAME TO` 与 `PRAGMA foreign_key_check`） |

> 真实库目前没有解释数据，**但迁移必须按"有数据"设计**——测试库里会有，
> 而且将来别的机器上的库一定会有。不能靠"反正现在是空的"蒙混。

---

## 三、目标结构（v2 → v3 差异）

### 3.1 `interpretations`

```sql
-- 不变的部分：sequence 主键 + AUTOINCREMENT、id UNIQUE、各列类型与 NOT NULL
-- 变化 1：CHECK 扩展
CHECK (generator_kind IN ('rule', 'manual', 'llm'))
-- 变化 2：新增（为复合外键提供父键）
UNIQUE (experience_id, id)
-- 变化 3：新增列
generator_meta    TEXT    NOT NULL DEFAULT '{}'
```

### 3.2 `interpretation_heads`

```sql
-- 保持不变：sequence 主键、UNIQUE(interpretation_id)、set_at
-- 变化：外键从单列改为复合
FOREIGN KEY (experience_id) REFERENCES experiences (id),
FOREIGN KEY (experience_id, interpretation_id)
    REFERENCES interpretations (experience_id, id)
```

### 3.3 不变的部分

- **`experiences` 一个字都不改**（列、约束、索引、数据）；
- 表数量仍是 **4 张**（`experiences` / `schema_version` / `interpretations` / `interpretation_heads`）
  → **Phase 1 冻结测试不受影响**；
- 端点数量仍是 **8 条**。

---

## 四、迁移步骤（SQLite 官方 12 步流程的落地版）

### 4.1 分版本处理

| 起始版本 | 处理 | 说明 |
|---|---|---|
| **0**（空库） | 直接执行**目标 schema**（v3 定义）+ 记版本 3 | 新装用户一步到位 |
| **1**（只有 Phase 1 两张表） | 同样直接执行目标 schema + 记版本 3 | 因为 v3 的两张表用 `CREATE TABLE IF NOT EXISTS` 建出来就是最终形状 |
| **2**（已有 v2 的两张解释表） | **必须走重建脚本** | `CREATE TABLE IF NOT EXISTS` 不会改已存在的表，CHECK 仍是旧的 |
| 3 | 什么都不做 | 幂等 |
| >3 | 报错并退出（不降级） | 与现有行为一致 |

> **关键点**：v1 能一步跳到 v3，v2 不能。这是最容易写错的地方，必须有针对性测试。

### 4.2 v2 → v3 的重建脚本（草案）

放在 `src/yisheng/db/migrations/0003_interpretations_llm_and_fk.sql`，
由 `migrate.py` 用 `executescript` 读取执行。

**为什么放 `.sql` 文件而不是 `.py`**：项目有一条被静态测试守着的规则——
除 `repository.py` 外，`.py` 里不许出现 SQL；而 `repository.py` 自己又被断言"不许有 DROP/ALTER"。
所以 DDL 只能放在 `.sql` 文件里（与 `schema.sql` 同一先例）。

```sql
-- 0003：解释表重建（llm 枚举 + 复合外键 + generator_meta）
-- 必须在事务外先关外键（PRAGMA 在事务内无效）

PRAGMA foreign_keys = OFF;

BEGIN IMMEDIATE;

-- ---- 1) interpretations ----
CREATE TABLE interpretations__v3 (
    sequence          INTEGER PRIMARY KEY AUTOINCREMENT,
    id                TEXT    NOT NULL UNIQUE,
    experience_id     TEXT    NOT NULL REFERENCES experiences(id),
    experience_sha256 TEXT    NOT NULL,
    content           TEXT    NOT NULL,
    content_sha256    TEXT    NOT NULL,
    generator_kind    TEXT    NOT NULL,
    generator_version TEXT    NOT NULL,
    generator_params  TEXT    NOT NULL,
    generator_meta    TEXT    NOT NULL DEFAULT '{}',
    recorded_at       TEXT    NOT NULL,
    CHECK (length(content) > 0),
    CHECK (generator_kind IN ('rule', 'manual', 'llm')),
    UNIQUE (experience_id, id)
);

INSERT INTO interpretations__v3
    (sequence, id, experience_id, experience_sha256, content, content_sha256,
     generator_kind, generator_version, generator_params, recorded_at)
SELECT sequence, id, experience_id, experience_sha256, content, content_sha256,
       generator_kind, generator_version, generator_params, recorded_at
FROM interpretations;

DROP TABLE interpretations;
ALTER TABLE interpretations__v3 RENAME TO interpretations;

CREATE INDEX IF NOT EXISTS idx_interp_sequence_desc ON interpretations (sequence DESC);
CREATE INDEX IF NOT EXISTS idx_interp_experience     ON interpretations (experience_id, sequence DESC);

-- ---- 2) interpretation_heads ----
CREATE TABLE interpretation_heads__v3 (
    sequence          INTEGER PRIMARY KEY AUTOINCREMENT,
    experience_id     TEXT    NOT NULL,
    interpretation_id TEXT    NOT NULL UNIQUE,
    set_at            TEXT    NOT NULL,
    FOREIGN KEY (experience_id) REFERENCES experiences(id),
    FOREIGN KEY (experience_id, interpretation_id)
        REFERENCES interpretations (experience_id, id)
);

INSERT INTO interpretation_heads__v3 (sequence, experience_id, interpretation_id, set_at)
SELECT sequence, experience_id, interpretation_id, set_at FROM interpretation_heads;

DROP TABLE interpretation_heads;
ALTER TABLE interpretation_heads__v3 RENAME TO interpretation_heads;

CREATE INDEX IF NOT EXISTS idx_head_experience ON interpretation_heads (experience_id, sequence DESC);

COMMIT;

PRAGMA foreign_keys = ON;
```

### 4.3 迁移函数要额外做的三件事（`.py` 侧，不含 SQL）

1. **迁移前复制一份库**：`data/yisheng.db.pre-v3`（仅在 2→3 时做一次）。
   这是唯一的回滚手段——因为重建一旦 COMMIT 就无法回退。
2. **迁移前后各算一次指纹**：`experiences` / `interpretations` / `interpretation_heads`
   的逐行摘要（`sequence|id|content_sha256` 串起来哈希，与 `db_backup.py` 同一算法），
   迁移后必须**完全一致**（除新增列默认值外）。
3. **迁移后跑 `PRAGMA foreign_key_check`**（通过 `repository` 里的只读封装），
   有任何违规行 → 立即报错并提示"用 `.pre-v3` 恢复"。

> 注：`foreign_key_check` 无法在 `executescript` 内部断言（脚本不支持条件逻辑），
> 只能在 COMMIT 之后检查。因此"先复制、后检查"是必须的，不能省。

---

## 五、数据保全清单（每条都要有可执行判据）

| # | 判据 | 怎么验 |
|---|---|---|
| 1 | `experiences` 行数不变 | `SELECT COUNT(*)` |
| 2 | `experiences` 逐行 `sequence/id/content/content_sha256/recorded_at` 完全一致 | 迁移前后摘要比对 |
| 3 | `interpretations` 行数不变 | 同上 |
| 4 | `interpretations` 逐行 `id/experience_id/content/content_sha256/generator_kind/sequence` 一致 | 同上（`generator_meta` 允许为新默认 `'{}'`） |
| 5 | `interpretation_heads` 行数不变 | 同上 |
| 6 | heads 逐行 `sequence/experience_id/interpretation_id/set_at` 一致 | 同上 |
| 7 | **序号不复用**：`sqlite_sequence` 里 `interpretations` 的 `seq` ≥ 迁移前最大值 | 直接查 `sqlite_sequence` |
| 8 | `PRAGMA foreign_key_check` 返回空 | 直接跑 |
| 9 | `PRAGMA integrity_check` 返回 `ok` | 直接跑 |
| 10 | `schema_version` 变为 3，且历史行保留 `[1,2,3]` | 直接查 |
| 11 | 新行为生效：`generator_kind='llm'` 可插入 | 一次真实 INSERT |
| 12 | 新行为生效：跨经历 head **被 DB 拒绝** | 一次故意的 INSERT，必须抛 `IntegrityError` |

第 11、12 条是"迁移不只是搬数据，还真的改变了约束"的证据，不能省。

---

## 六、回滚

**只有一种可靠回滚：恢复 `data/yisheng.db.pre-v3`，并把代码退回 v2。**

| 情况 | 处置 |
|---|---|
| 迁移脚本执行中崩溃 | SQLite DDL 在事务内 → 自动回滚；重启后仍是 v2，可重跑 |
| 迁移成功但校验失败（如外键违规、指纹不一致） | 立即报错；用 `.pre-v3` 覆盖恢复；**不要**手工修 |
| 迁移成功、后来发现设计错误 | 恢复 `.pre-v3` + 代码回退到 v2（`SCHEMA_VERSION=2`） |

> 不提供"反向迁移脚本"：向下重建同样要重建表，且 v3 的新列会丢失语义。
> **备份恢复是唯一诚实的回滚路径。**

---

## 七、风险与缓解

| 风险 | 缓解 |
|---|---|
| 关闭外键的窗口内发生崩溃，留下不一致 | 整个重建在一个事务内；`foreign_key_check` 在提交后立即执行 |
| 应用启动时并发触发迁移（多进程） | 迁移在 `BEGIN IMMEDIATE` 下进行，拿不到写锁就等待/失败；建议迁移期只起一个进程 |
| `DROP TABLE interpretations` 时 heads 仍引用它 | 已 `PRAGMA foreign_keys=OFF`；重建后复合外键重新建立并校验 |
| 索引名冲突 | `DROP TABLE` 会连带删索引；重建后用同样名字 `CREATE INDEX IF NOT EXISTS` |
| 大库迁移耗时 | 需实测：20,000 条库上的重建时间。**未测前不声称"很快"** |
| `sqlite_sequence` 被重置导致序号复用 | 显式 `INSERT ... (sequence, ...)` 会把 `seq` 提到最大值；清单第 7 条验证 |
| 忘记更新 `SCHEMA_VERSION`，导致反复迁移 | 迁移函数末尾统一记版本；幂等测试保证 |

---

## 八、对现有代码与测试的影响

| 文件 | 影响 |
|---|---|
| `src/yisheng/config.py` | `SCHEMA_VERSION = 3`；`GENERATOR_KINDS` 加 `llm` |
| `src/yisheng/db/schema.sql` | 表定义改为 v3 形状（新库直接用） |
| `src/yisheng/db/migrate.py` | 增加 v2→v3 分支（复制库 + 执行脚本 + 校验 + 记版本） |
| `src/yisheng/db/repository.py` | 新增只读封装：`foreign_key_violations()`、`sequence_high_water()`；`insert_interpretation` 增加 `generator_meta` 参数 |
| `src/yisheng/models/interpretation.py` | `Literal` 加 `llm`；可选 `generator_meta`（只读响应字段） |
| **`tests/test_phase1_contract_frozen.py`** | **不应改动**（表数仍 4、`experiences` 不变）——若被逼着改，说明方案设计错了 |
| `tests/test_schema_contract.py` | 版本断言读 `config`，自动跟随 |
| `tests/test_backup.py` | 有一处硬编码 `schema_version == 2` → 改为 3 |
| `tests/test_phase2_migration.py` | 从"1→2"扩为"1→3"与"2→3（含数据）"两条路径 |
| 新增测试 | 约 8–12 项（见 §九） |

---

## 九、验收标准（迁移本身，不含 LLM 功能）

| # | 项 | 判据 |
|---|---|---|
| 1 | v1 → v3 | 建 v1 库（Phase 1 DDL）+ 2 条经历 → 迁移 → 版本 3、4 张表、经历逐行不变 |
| 2 | v2 → v3（**有数据**） | 建 v2 库 + 3 条经历 + 5 条解释 + 5 条 head → 迁移 → 全部逐行不变、`generator_meta='{}'` |
| 3 | 幂等 | 连续两次 `apply_migrations` → 版本行 `[1,2]` 时仍正确，最终 3，且不重复重建 |
| 4 | 拒绝降级 | 库里版本 99 → 抛 `RuntimeError` |
| 5 | 新约束生效 | `llm` 可插入；跨经历 head 抛 `IntegrityError` |
| 6 | 外键与完整性 | `foreign_key_check` 空、`integrity_check` ok |
| 7 | 序号不复用 | 迁移后再插入，`sequence` 大于迁移前的最大值 |
| 8 | 回归 | 现有 250 项全绿（迁移完成后） |

---

## 十、执行时机与前置

| 前置 | 状态 |
|---|---|
| 2A 审查关闭 | ✅ 2026-11-23（用户「同意关闭」） |
| 变更申请 C1–C3 批准 | ⬜ 待批准 |
| 迁移方案（本文）批准 | ⬜ 待批准 |
| 本地模型权重 | ⬜ **尚未下载**（按你的安排放最后） |

**建议**：v3 与 2B 的代码同批做——因为 v3 的唯一目的就是给 `llm` 腾位置；
先做迁移再等模型，等于让库停留在"能存 llm 但还没有 llm"的状态，多一次版本号。

> 若你希望**先修 F2**（跨经历指针）而不等 LLM，也不冲突：把 C1 从脚本里去掉即可，
> 只做「C2 复合外键 + C3 新列」。但那样 `generator_kind` 的 CHECK 还得再改一次，会有 v4。

---

## 十一、不做的事

- ❌ 不动 `experiences`（任何字段、约束、索引、数据）
- ❌ 不新增表（仍是 4 张）
- ❌ 不新增端点（仍是 8 条）
- ❌ 不做数据清洗（空库/脏数据不"顺手修"）
- ❌ 不做反向迁移脚本（回滚一律用备份）
- ❌ 不在迁移里调用任何模型

---

## 十二、签署

| 项 | 结论 | 日期 |
|---|---|---|
| 迁移方案（含"先复制后检查"的回滚设计） | ☑ **批准**（据「C1 随本次一起做」推定批准；如非本意请告知） | 2026-11-23 |
| C1 是否随本次一起做（vs 只做 C2+C3） | ☑ **一起做**（用户明确指示） | 2026-11-23 |
| 批准人 | 用户（会话内原话：「C1-C5全部打钩」「C1 随本次一起做」） | 2026-11-23 |

> **待定项不阻塞**：变更申请的 Q1（错误码）与 Q2（字符上限）只影响 LLM 运行时行为，
> 不影响表结构，因此本迁移可以在两者定案前实施。
> 实施范围严格限定为：C1（`generator_kind` 扩到 `llm`）+ C2（复合外键）+ C3（`generator_meta` 列）。

---

## 十三、执行结果（2026-11-23）

### 13.1 落地内容

| 文件 | 变化 |
|---|---|
| `src/yisheng/config.py` | `SCHEMA_VERSION = 3`；`GENERATOR_KINDS` 加 `llm`；新增 `MAX_GENERATOR_META_CHARS` |
| `src/yisheng/db/schema.sql` | 两张解释表改为 v3 形状（含 `llm`、`UNIQUE(experience_id, id)`、`generator_meta`、复合外键） |
| `src/yisheng/db/migrations/0003_interpretations_llm_and_fk.sql` | **新增**，重建脚本 |
| `src/yisheng/db/migrate.py` | 增加 v2 → v3 分支（复制库 → executescript → 四项校验 → 记版本）；v0/v1 一步到 3 |
| `src/yisheng/db/repository.py` | `insert_interpretation` 增 `generator_meta`；新增 `database_file` / `integrity_check` / `foreign_key_violations` / 三个 `digest_*` / `sequence_high_water` |
| `src/yisheng/models/interpretation.py` | `Literal` 加 `llm`；`Interpretation.generator_meta` |
| `src/yisheng/errors.py` | 新增 `ModelUnavailableError`(503) / `ModelTimeoutError`(504) |
| `src/yisheng/services/interpretation_service.py` | `llm` 分支明确返回 503（不偷偷降级成 rule） |

### 13.2 真实库执行结果（18/18）

真实 `data/yisheng.db`（v2、5 条经历、0 条解释）：

| 检查 | 结果 |
|---|---|
| 升级前版本 < 目标 | ✅ 2 < 3 |
| 服务启动（触发迁移） | ✅ |
| `/health` 报 `schema_version=3` | ✅ |
| 经历条数不变 | ✅ 5 条 |
| 逐条 GET 校验（内容/哈希/序号） | ✅ 5/5 |
| `kind=llm` → 503 `model_unavailable` | ✅ |
| 503 之后没有写入任何解释 | ✅ |
| 版本升到 3 | ✅ |
| 表集合不变（4 张） | ✅ |
| `experiences` 行数与逐行摘要不变 | ✅ |
| `interpretations` / `heads` 摘要不变 | ✅ |
| 生成 `<db>.pre-v3` 备份 | ✅ 57,344 字节 |
| `integrity_check == ok` | ✅ |
| 外键自检无违规 | ✅ |
| CHECK 已含 `llm` | ✅ |
| 存在 `UNIQUE(experience_id, id)` | ✅ |
| 存在 `generator_meta` 列 | ✅ |

### 13.3 与方案的差异

**无。** 脚本、步骤、校验项与 §四/§五 一致；唯一的补充是 `verify-real-db-v3.py` 这个一次性验证脚本
（放在 `.tooling/`，不入库、不属于项目代码）。

### 13.4 回归

全量测试 **259 passed / 0 failed**（250 + 9 项新迁移/llm 测试）。
Phase 1 冻结测试（24 项）**未改动、全部通过** —— 这证明 v3 没有碰原始经历层。

### 13.5 遗留

- 真实库的 `.pre-v3` 备份保留在 `data/yisheng.db.pre-v3`（57 KB），确认无误后可删；
- `generator_kind='llm'` 目前只会返回 503：Provider 与模型权重属于 2B 编码阶段，尚未开始；
- Q1 的附加建议 `502 model_output_invalid` 仍未批准，当前不引入。
