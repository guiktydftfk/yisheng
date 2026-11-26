# 忆生 Phase 1 — 最终冻结报告

> **报告性质**：Phase 1 代码冻结 + 结项依据
> **冻结时间**：2026-11-10
> **冻结对象**：`D:\LivingMemory` 中 `src/`、`tests/`、`scripts/`、文档与配置
> **依据**：两轮外部审查意见（第一轮 P0/D、第二轮 P1/P2/文档调整）
> **结论摘要**：**10 项复审要求中 9 项已完成并有证据；1 项（目标机验收）因目标机不是本机而待执行。**
> **2026-11-20 补记：10/10 已完成 —— P1-1 已在目标机（i9-13900HX / RTX 4060 / 48GB）执行通过，证据见 §十。**
> 因此 Phase 1 **代码冻结已成立**，**正式结项待目标机验收通过后生效**。

---

## 一、冻结声明（先说要紧的）

1. **自本报告起，Phase 1 代码冻结。** 除「修复目标机验收暴露的问题」外，不再改动实现。
2. **不进入 Phase 2。** 未新增任何认知模块、未新增表、未新增认知字段、未修改任何模型。
3. **契约变更只新增了一条**（`metadata` 长度上限，见 §四 C8），其余均为实现修正与文档修正。
4. **目标机验收是本阶段唯一未关闭项**（见 §六）。在它通过前，本报告是「冻结报告」而非「结项通过报告」。
   （**2026-11-20：已在目标机通过，见 §十**）

---

## 二、第二轮复审要求逐项处置

### P1（必要事项）

| # | 要求 | 状态 | 证据 |
|---|---|---|---|
| P1-1 | 在用户实际 Windows 11 目标设备上运行 `acceptance_check.py` | ✅ **完成（2026-11-20，目标机本机）** | 目标机 = 本机：i9-13900HX / RTX 4060 Laptop / 47.69 GiB / Windows 11 25H2。**178 passed**、验收 **15/15**、`bench.py` 已重测。详见 `环境适配记录-本机.md`、`性能基线.md` 第六节与本文 §十 |
| P1-2 | 使用 Python 3.12 **完整版**重新进行环境验收 | ✅ **完成** | 安装完整版 CPython 3.12.8（含完整 `Lib/`、`venv`、`ensurepip`、`ctypes`、`lzma`、`bz2`、`ssl`），`pip check` 无冲突；用它跑出 **178 passed** 与验收 **15/15**。详见 §三 |
| P1-3 | 明确 `metadata` 最大长度，防止无上限输入 | ✅ **完成** | 新增 `MAX_METADATA_CHARS = 10_000`；`metadata` 超限 → 422；新增 `tests/test_metadata_limit.py`（10 项）。属契约变更 **C8** |
| P1-4 | 提交 SQLite 数据库备份与恢复方案 | ✅ **完成** | `scripts/db_backup.py`（SQLite `backup()` API + 内容指纹校验）+ `docs/备份与恢复.md` + `tests/test_backup.py`（6 项，含"备份能捕获 WAL 中已提交数据"） |

### P2（补充事项）

| # | 要求 | 状态 | 证据 |
|---|---|---|---|
| P2-5 | 补充公元 1 年、9999 年等极端时间值测试 | ✅ **完成，且发现并修掉一个 500 bug** | 新增 `tests/test_extreme_time.py`（13 项）。**实测发现**：`0001-01-01T00:00+08:00`、`9999-12-31T23:59:59-08:00` 在 UTC 换算时溢出 → 旧实现返回 **HTTP 500**。已改为服务层捕获 `OverflowError` → **400 `invalid_occurred_at`** |
| P2-6 | 明确 FULL 模式的持久性保证边界，不描述为绝对断电安全 | ✅ **完成** | README 新增「持久性保证的边界」表；明确"不把 FULL 描述为绝对断电安全"，并写明未做真实断电实验 |
| P2-7 | 保存可复现的性能测试脚本和环境信息 | ✅ **完成** | `scripts/bench.py`（先打印环境信息再测）+ `docs/性能基线.md`（环境表 + 四类测量 + 波动说明 + 未测项） |

### 文档调整

| # | 要求 | 状态 | 证据 |
|---|---|---|---|
| 8 | 明确四个正式业务 API 路径与 FastAPI 文档路由的区别 | ✅ **完成** | README「API」节开头新增说明：业务端点恰好 4 条；`/docs`、`/redoc`、`/openapi.json` 是框架文档路由，不属业务契约；契约测试只断言业务路径集合 |
| 9 | 明确 `GET /experiences` 返回摘要，完整经历必须根据 UUID 获取 | ✅ **完成** | README 列表节与 `运行说明.md` 均加粗写明；并新增一句"列表响应里任何字段都不是完整经历" |
| 10 | Phase 2 不得将 `content_preview` 当作原始经历全文 | ✅ **完成** | README「下一步」新增 **Phase 2 硬约束**：取完整 content 必须走 `GET /experiences/{id}` 并校验 `content_sha256`；`content_preview` 只是截断片段 |

**汇总：10 项中 9 项完成，1 项（P1-1）待目标机执行。**

---

## 三、最终测试与验收证据

### 3.1 完整版 Python 环境（P1-2）

| 项 | 值 |
|---|---|
| 解释器 | `D:\LivingMemory\.tooling\python312-full\tools\python.exe` |
| Python | **3.12.8（完整版 CPython，非 embeddable）** |
| 标准库完整性 | `venv` / `ensurepip` / `ctypes` / `lzma` / `bz2` / `ssl` / `decimal` / `xml` 均可导入 |
| SQLite | 3.45.3 |
| 依赖 | fastapi 0.162.0 / pydantic 2.14.3 / uvicorn 0.54.0 / starlette 1.10.0 / pytest 9.2.0 / httpx 0.28.1 |
| `pip check` | `No broken requirements found.` |
| 平台 | Windows-11-10.0.26200-SP0 |

> 说明：本环境用官方 CPython 完整版（NuGet 分发）+ 与 embeddable 环境相同的依赖版本组装。
> **不是** `python -m venv` 的标准部署流程（那一步仍列入未验证）。

### 3.2 `pytest --collect-only -q`（逐条 nodeid 模式）

```
tests/test_backup.py: 6
tests/test_cursor_bounds.py: 15
tests/test_extreme_time.py: 13
tests/test_health.py: 11
tests/test_integrity.py: 6
tests/test_metadata_limit.py: 10
tests/test_metadata_raw.py: 8
tests/test_observe.py: 12
tests/test_persistence.py: 8
tests/test_scenarios.py: 22
tests/test_schema_contract.py: 33
tests/test_sequence_autoincrement.py: 9
tests/test_validation.py: 25
```

**合计 178 项 / 13 个测试文件。**

### 3.3 `pytest` 完整结果

```
178 passed, 1 warning in 32.72s
```

（唯一 warning 是 starlette 对 httpx 的弃用提示，与项目代码无关。）

### 3.4 测试分层分布

| marker | 数量 |
|---|---|
| `api` | 116 |
| `contract` | 33 |
| `sqlite` | 24 |
| `integrity` | 6 |
| `static` | 4 |
| `repository` | 3 |

> 同一测试可带多个 marker，因此合计大于 178。

### 3.5 真实环境验收（完整版 Python，真 HTTP + 真 kill/restart）

`scripts/acceptance_check.py` → **15 项全过**：

| # | 项 | 结果 |
|---|---|---|
| 1–3 | Python / SQLite / 依赖版本 | ✅ 3.12.8 / 3.45.3 / 8 个依赖 |
| 4 | 服务可启动 | ✅ `127.0.0.1:10028` |
| 5 | 仅监听 127.0.0.1 | ✅ `TCP 127.0.0.1:10028 … LISTENING` |
| 6 | `POST /observe` | ✅ 201 + UUID |
| 7 | `GET /experiences` | ✅ 200，`seqs` 降序，`has_more=True` |
| 8 | `GET /experiences/{id}` | ✅ 200，内容一致 |
| 9 | `GET /health` | ✅ 默认 `unknown/null`；`probe=write` → `writable/true` |
| 10 | 关闭进程 | ✅ pid 已终止 |
| 11 | 重新启动 | ✅ |
| 12 | 重启后按原 UUID 取回 | ✅ 200 |
| 13 | content 与 sha256 一致 | ✅ 重启后未变 |
| 14 | 真实服务下分页 | ✅ 3 页 / 7 条，无重复、严格降序 |
| 附 | 直接查库校验 | ✅ 哈希与落盘一致 |

### 3.6 自验套件

`scripts/verify_all.py` → **68 项全过**（含真实 HTTP、进程重启、篡改检测、游标越界、health 五态）。

### 3.7 性能基线（可复现）

见 `docs/性能基线.md`。摘要：

| 场景 | 结果 |
|---|---|
| 单条提交写入（≈`POST /observe`） | **172.8 条/秒**（5.79 ms/条，FULL） |
| 单事务批量写入 | **18,541.6 条/秒** |
| 全量分页 20,000 条（limit=97） | 207 页 / 0.25 s，中位 1.07 ms/页 |
| 单页最大负载（100×100,000 字符） | 响应 **91 KB**，162.9 ms（主要花在 SHA-256 校验） |

---

## 四、最终契约（Phase 1 冻结版）

### 4.1 三条架构契约（不变）

1. **经历身份永久不可变**：UUID v4，写入后永不改变，全系统引用标识。
2. **排序与分页确定性**：`id` 与 `sequence` 分离；`sequence` 用 `INTEGER PRIMARY KEY AUTOINCREMENT`；
   `recorded_at` 服务端生成；`occurred_at` 客户端可传但须带时区；列表 `sequence DESC` + Keyset Cursor。
3. **Phase 1 功能边界**：纯 append-only 记录系统，无理解/关联/摘要/反思/信念/认知状态。

### 4.2 契约变更清单（累计，含本轮）

| 编号 | 变更 | 来源 | 批准状态 |
|---|---|---|---|
| C1 | `metadata` 类型 `object` → **`str`** | 第一轮 | 已批准 |
| C2 | `/health` 三态 `db_writable` + `db_write_status`；默认不探测 | 第一轮 | 已批准 |
| C3 | 新增 `data_integrity_error`（500） | 第一轮 | 已批准 |
| C4 | 游标上界 = `2^63-1`，越界 → 400 | 第一轮 | 已批准 |
| C5 | `sequence` 表述修正（已提交不复用／回滚可复用／允许空洞） | 第一轮 | 已批准 |
| C6 | 表集合表述改为「应用自定义表」 | 第一轮 | 已批准 |
| C7 | `synchronous = FULL` | 第一轮 | 已批准 |
| **C8** | **`metadata` 上限 10,000 字符** | **第二轮 P1-3** | **本报告提交批准** |

> C8 说明：只限长度，仍**不解析、不校验结构**。取 10,000 字符的理由：约 `content` 上限的 1/10，
> 足够容纳标签/结构化附注，又不会让单行膨胀影响 WAL 与分页。
> 若你认为该值不合适，改 `config.MAX_METADATA_CHARS` 一处即可（测试会随之校验）。

### 4.3 四个业务端点的最终行为（不变）

| 端点 | 关键行为 |
|---|---|
| `POST /observe` | 201 返回 `id/sequence/recorded_at/occurred_at`；`metadata` 为原始字符串（≤10,000 字符）；`occurred_at` 无时区或 UTC 换算越界 → **400** |
| `GET /experiences` | 200，**摘要列表**（无 content 全文），`sequence DESC`，`next_cursor`；游标非法/越界 → 400 |
| `GET /experiences/{id}` | 200 完整对象；404 不存在；400 非 UUID；**500 `data_integrity_error`** 内容与哈希不符 |
| `GET /health` | 200；`db_writable` 三态 + `db_write_status` 五态；默认不写入，`?probe=write` 才探测 |

> 框架文档路由 `/docs`、`/redoc`、`/openapi.json` 不属业务契约。

### 4.4 数据库 Schema（冻结，无结构变更）

```sql
CREATE TABLE IF NOT EXISTS experiences (
    sequence       INTEGER PRIMARY KEY AUTOINCREMENT,
    id             TEXT    NOT NULL UNIQUE,
    recorded_at    TEXT    NOT NULL,
    occurred_at    TEXT,
    content        TEXT    NOT NULL,
    source         TEXT,
    context        TEXT,
    outcome        TEXT,
    metadata       TEXT,               -- 原始字符串，≤10,000 字符（应用层约束）
    content_sha256 TEXT    NOT NULL,   -- 仅针对 content
    CHECK (length(content) > 0),
    CHECK (recorded_at IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_exp_sequence_desc ON experiences (sequence DESC);
CREATE INDEX IF NOT EXISTS idx_exp_recorded_at   ON experiences (recorded_at);
CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL PRIMARY KEY, applied_at TEXT NOT NULL);
```

**应用自定义表**：`{experiences, schema_version}`（物理库另有 `sqlite_sequence`，属 SQLite 内部表）。
**结构版本**：`schema_version = 1`。

---

## 五、本轮新发现并修复的缺陷（不在复审清单内）

| 缺陷 | 发现方式 | 修复 | 回归测试 |
|---|---|---|---|
| 极端时间 UTC 换算溢出 → **HTTP 500** | 补 P2-5 测试时实测发现 | 服务层捕获 `OverflowError`/`OSError` → 400 `invalid_occurred_at` | `tests/test_extreme_time.py`（13 项，含 4 个越界用例 + 2 个"不误伤"用例） |

> 这已经是**第三个**"只有做边界测试才会暴露的 500"（前两个：超范围游标、`limit` 校验缺失）。
> 结论：**边界测试比 happy path 更能暴露真实问题。** 这条经验应带到 Phase 2。

---

## 六、仍未完成 / 未验证（结项前必须知道）

| # | 项 | 状态 | 影响 |
|---|---|---|---|
| **1** | **目标机（i9-13900HX / 48GB）运行 `acceptance_check.py`** | ✅ **已完成（2026-11-20）** | 目标机即本机，硬件核对一致（i9-13900HX / RTX 4060 / 47.69 GiB）；验收 **15/15**。见 §十 |
| 2 | 目标机 `pytest` 全绿 | ✅ **已完成（2026-11-20）** | **178 passed in 10.05 s**。见 §十 |
| 3 | 真实断电下的 `synchronous=FULL` | ❌ 未验证 | 持久性只有逻辑推断 + 吞吐实测 + 进程重启测试；**不声称绝对断电安全** |
| 4 | 标准 `python -m venv` 部署流程 | ✅ **已完成（2026-11-20）** | 已建 `.venv` 并全程使用；本机需 `--without-pip` + 单独 bootstrap，原因见 `环境适配记录-本机.md` §三 C/D |
| 5 | 百万级数据 / 长时间运行 | ❌ 未测 | 最大测到 20,000 条 |
| 6 | 并发写入吞吐 | ❌ 未系统测量 | 只测单线程顺序写 |
| 7 | 真实故障后的备份恢复演练 | ❌ 未验证 | 只有测试内模拟恢复 |
| 8 | 多模型复测共识 | ❌ 不成立 | 只有 Qwen3.8 Max 完成复测（GLM-5.3 中断、V4-Pro 路由故障） |

---

## 七、目标机验收待办（照做即可结项）

> ✅ **2026-11-20 已在目标机上执行完毕，结果见 §十。本节保留为当时的操作步骤，便于复现。**

在那台 Windows 11 / i9-13900HX 机器上：

```powershell
# 1. 取代码（GitHub 仓库或直接拷贝项目目录）
git clone https://github.com/guiktydftfk/yisheng.git
cd yisheng

# 2. 标准部署（完整版 Python 3.12 + venv）
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install pytest httpx

# 3. 全量测试
python -m pytest                      # 期望：178 passed

# 4. 真实环境验收（真 HTTP + 真重启）
python scripts\acceptance_check.py    # 期望：通过 15 项，失败 0 项

# 5. 性能基线（记录该机器数字）
python scripts\bench.py
```

把 **4 与 5 的输出贴回**，我据此把本报告 §六 的第 1、2 项关闭，并出具「结项通过」的最终版本。

> 注意：那台机器若有系统 Python 3.12，请用**完整版**（不是 store 版占位符）。
> 若 `python` 不可用，用完整安装路径调用。

---

## 八、冻结后的行动边界

| 允许 | 不允许 |
|---|---|
| 修复目标机验收暴露的问题（修完补测试） | 进入 Phase 2 |
| 修正文档中的事实错误 | 新增数据库表 / 认知字段 |
| 补测「未验证」清单中的项 | 引入 LLM 调用 / 语义分析 / 摘要 / 关联 / 反思 / 信念 / 认知状态 |
| 调整 C8 的数值（改一处常量 + 测试） | 修改 ChatGLM3 等其他模型 |
| —— | 擅自修改已冻结的契约措辞（需走变更批准） |

---

## 九、一句话结项判断

**Phase 1 的实现与测试已经稳定，代码冻结成立；**
**9/10 项复审要求已完成并有可复现证据，剩 1 项需要在你的目标机上跑一次脚本。**

**在那之前，本报告是「冻结报告」；跑完并把输出贴回，才升级为「结项通过」。**

> **2026-11-20 更新：目标机脚本已跑完（178 passed / 验收 15 项全过），10/10 完成。**
> **本报告自即日起由「冻结报告」升级为「结项通过」，依据见 §十。**

---

## 十、目标机验收完成（2026-11-20 补记）

> 执行环境详见 `环境适配记录-本机.md`；性能数字详见 `性能基线.md` 第六节。

### 10.1 目标机核对（任务书 vs 实测）

| 项 | 任务书 | 实测 | 结论 |
|---|---|---|---|
| CPU | i9-13900HX | `13th Gen Intel(R) Core(TM) i9-13900HX`，32 逻辑 CPU | ✅ |
| GPU | RTX 4060 | `NVIDIA GeForce RTX 4060 Laptop GPU` | ✅ |
| 内存 | 48 GB | 47.69 GiB | ✅ |
| 系统 | Windows 11 | Windows 11 25H2 build 26200.9711 | ✅ |

> §六 第 1 项当时写的「本机是 12 代 Alder Lake-P / 16 逻辑核」指的是**做冻结的那台机器**。
> 目标机是另一台，本次在其上执行，机型描述一致。

### 10.2 执行结果

| 项 | 命令 | 结果 |
|---|---|---|
| 全量测试 | `python -m pytest` | **178 passed, 1 warning in 10.05 s** |
| 真实环境验收 | `python scripts\acceptance_check.py` | **通过 15 项，失败 0 项**（首次 `127.0.0.1:2062`；项目上提到根后重跑为 `127.0.0.1:8765`，同样是真 HTTP + 真重启） |
| 自验脚本 | `python scripts\verify_all.py` | 通过 64、失败 1、跳过 1（失败项为环境性误报，见 10.3③） |
| 性能基线 | `python scripts\bench.py` | 已完成，见 `性能基线.md` 第六节 |
| 依赖一致性 | `pip check` | `No broken requirements found.` |

验收中与本项直接相关的 4 条：

- 5. 仅监听 `127.0.0.1`（`netstat` 实测）
- 10. 服务进程可正常关闭
- 12. 重启后仍能按原 UUID 获取
- 13. 重启后 `content` 与 `content_sha256` 均未变

### 10.3 适配中发现的三个问题（均为环境问题，未触及契约）

| # | 问题 | 性质 | 处置 |
|---|---|---|---|
| ① | `requirements.txt` 无 UTF-8 声明，在 cp936 下 `pip install -r` 直接 `UnicodeDecodeError` | **项目可移植性缺陷** | 首行加 `# -*- coding: utf-8 -*-`（已入库） |
| ② | 当前 DSH 会话沙箱下，Python 用 `mode=0o700` 建的临时目录不可写 → `ensurepip`/`pip`/`pytest` 的 `tmp_path` 全崩 | **会话沙箱限制，非项目缺陷** | 工程外 `sitecustomize.py` 注入 `PYTHONPATH`，**项目代码零改动、不入库** |
| ③ | `verify_all.py` 的「默认端口必须空闲」前提被本机一个无关进程占用 `0.0.0.0:8000` 触发 | **脚本前提未覆盖的场景** | 不改脚本；记录为已知前提（本项目自身拒绝绑定非回环地址，该项断言在验收第 5 项已独立证明） |

### 10.4 结项结论

- **P1-1 关闭**；§六 第 1、2、4 项一并关闭（目标机验收、目标机 pytest、venv 部署流程）。
- **10/10 复审要求完成**，本报告升级为「结项通过」。
- **不进入 Phase 2**：Phase 2 需要单独的批准，本报告不构成批准。
  > **2026-11-20 后记**：Phase 2 已在同日另行批准并实现（提案 → `Phase2-契约提案-v1-待批准.md`，
  实现 → `Phase2-实现说明.md`；端点 4→8、测试 178→218）。Phase 1 的契约与行为未变。

### 10.5 仍不成立、不许被曲解的声明

| 项 | 状态 |
|---|---|
| 并发写入吞吐 | 仍未测（只有单线程顺序写） |
| 百万级数据 / 长时间运行 | 仍未测（最大 20,000 条） |
| 真实断电安全 | 仍未验证；`synchronous=FULL` 不声称绝对断电安全 |
| 真实故障后的备份恢复演练 | 仍未演练（只有测试内模拟） |
| 多模型复测共识 | 仍不成立（只有 Qwen3.8 Max 完成复测） |
| 依赖版本 | 有补丁级漂移：fastapi 0.162.0 → 0.165.0、pydantic 2.14.3 → 2.14.4 |
| 项目位置 | ✅ 已恢复原布局：`D:\LivingMemory\` 即项目根（2026-11-20 由 `忆生-DSH迁移包\01_项目\` 上提，与 `docs/` 默认路径一致） |
