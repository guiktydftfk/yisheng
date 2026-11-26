# Phase 2 错误码矩阵

> **用途**：供独立审查逐行核对「什么输入 → 什么状态码 → 什么 `error` 值 → 为什么不是另一个」。
> **依据**：2026-11-23 用 26 个真实请求逐条实测（脚本 `.tooling/probe-error-matrix.py`），
> **不是**从代码推演出来的表。
> 相关：`Phase2-实现说明.md`、`契约索引.md`

---

## 一、统一错误体

所有错误响应形状一致（`errors.py::_error`）：

```json
{ "error": "<机器可读类别>", "detail": <人类可读细节 | 列表 | 对象> }
```

`error` 的取值集合（当前只有这 6 类 + 2 个框架默认）：

| `error` | 出自 |
|---|---|
| `validation_error` | pydantic 请求体校验（422） |
| `invalid_limit` | `limit` 越界（422） |
| `invalid_cursor` | 游标无法解码 / 越界（400） |
| `invalid_occurred_at` | `occurred_at` 无时区 / 越界（400） |
| `bad_request` | 路径参数不是合法 UUID（400） |
| `not_found` | 经历或解释不存在（404） |
| `method_not_allowed` | 修改/删除类动作（405） |
| `data_integrity_error` | 存储内容与哈希不一致（500） |
| `model_unavailable` | 本地模型未接入/未启动（503，v3） |
| `model_timeout` | 本地模型生成超时（504，v3；当前无模型，故不可触发） |

---

## 二、状态码的选择规则（先定规则，再看表）

| 码 | 含义（本项目口径） | 用于 |
|---|---|---|
| **400** | 请求**格式**能解析，但值的**语义**不对 | UUID 非法、游标非法、`occurred_at` 无时区 |
| **404** | 目标**不存在** | 经历 / 解释 / 当前解释不存在 |
| **405** | 方法**在语义上被禁止**（不是"没实现"） | 一切 `PUT`/`PATCH`/`DELETE` |
| **422** | 请求体**结构**不合法（缺字段、超长、类型错、互斥字段） | pydantic 层；`limit` 越界 |
| **500** | **服务端数据**坏了，客户端无从修正 | `content` 与 `content_sha256` 不一致 |

两条容易误判的规则：

1. **`occurred_at` 无时区是 400 而不是 422**：pydantic 能解析这个字符串，错的是它的语义；
   Phase 1 的契约明确要求 400（见 `Phase1-最终冻结报告` §四）。因此这条校验放在服务层，不在模型里。
2. **`limit` 越界是 422 而不是 400**：`limit` 是分页参数、有明确取值范围，
   越界属于"请求体/查询参数不合法"，与 pydantic 的 422 一致（同一处 `validate_limit` 兜住，不重复校验）。

---

## 三、矩阵（实测结果）

### 3.1 Phase 1 端点

| # | 请求 | 状态码 | `error` | 为什么不是别的 |
|---|---|---|---|---|
| 1 | `POST /observe` 空体 `{}` | **422** | `validation_error` | 缺必填 `content`，结构问题 |
| 2 | `POST /observe` `occurred_at` 无时区 | **400** | `invalid_occurred_at` | 能解析、语义错（契约要求 400） |
| 3 | `POST /observe` 伪造 `recorded_at` | **422** | `validation_error` | `extra="forbid"`，字段不存在即结构错 |
| 4 | `GET /experiences/not-a-uuid` | **400** | `bad_request` | 路径参数格式错，不是"不存在" |
| 5 | `GET /experiences/<合法但不存在的 UUID>` | **404** | `not_found` | 格式对、目标无 |
| 6 | `GET /experiences?limit=0` | **422** | `invalid_limit` | 范围错（1..100） |
| 7 | `GET /experiences?cursor=zzz` | **400** | `invalid_cursor` | 不是合法 base64 / 前缀错 |
| 8 | `GET /experiences?cursor=<s:2^63>` | **400** | `invalid_cursor` | 超出 SQLite INTEGER；**绝不能是 500** |
| 9 | `PUT /experiences/{id}` | **405** | `method_not_allowed` | 契约禁止修改（不是 404，也不是 501） |
| 10 | `DELETE /experiences/{id}` | **405** | `method_not_allowed` | 同上 |

### 3.2 Phase 2 写入（`POST /interpretations`）

| # | 请求 | 状态码 | `error` | 为什么不是别的 |
|---|---|---|---|---|
| 11 | `experience_id` 不是 UUID | **400** | `bad_request` | 先用格式检查，未进入业务 |
| 12 | `experience_id` 合法但不存在 | **404** | `not_found` | `ExperienceNotFoundError` → 404 |
| 13 | `generator_kind=rule` 却带 `content` | **422** | `validation_error` | 互斥字段：规则生成器不接受外来正文 |
| 14 | `generator_kind=manual` 却无 `content` | **422** | `validation_error` | 缺必填（manual 必须有正文） |
| 15 | `generator_kind=bogus` | **422** | `validation_error` | `Literal` 只允许 rule/manual/llm |
| 15b | `generator_kind=llm` 且带 `content` | **422** | `validation_error` | llm 同样不接受外来正文 |
| 15c | **`generator_kind=llm`（Provider 未配置）** | **503** | `model_unavailable` | 环境未就绪，不是请求错；**且不写入任何数据** |
| 15d | `llm` 调用超时 | **504** | `model_timeout` | 可重试（或减小输入）；不写入 |
| 15e | `llm` 输出不合 `interp-1`（含引文定位失败） | **500** | `model_output_invalid` | 不是客户端的错（content 由服务端生成）；502 未获批，故归 500 |
| 15f | `llm` 生成正文超过 20,000 字符 | **500** | `model_output_too_large` | 契约 Q2=A：按"生成失败"处理，**不是 422** |
| 16 | `generator_params` 超 10,000 字符 | **422** | `validation_error` | 长度上限，模型层拦 |
| 17 | 正常建解释 | **201** | — | 返回 `{id, sequence, experience_id, recorded_at}` |

### 3.3 Phase 2 读取

| # | 请求 | 状态码 | `error` | 说明 |
|---|---|---|---|---|
| 18 | `GET /interpretations/nope` | **400** | `bad_request` | 路径参数格式错 |
| 19 | `GET /interpretations/<不存在的 UUID>` | **404** | `not_found` | 目标无 |
| 20 | `GET /experiences/{id}/interpretation`（有解释） | **200** | — | 返回当前解释 |
| 21 | `GET /experiences/{id}/interpretation`（无解释） | **404** | `not_found` | "还没有解释"，`detail` 与"经历不存在"可区分 |
| 22 | `GET .../interpretations?limit=101` | **422** | `invalid_limit` | 与经历列表同一处校验 |
| 23 | `GET .../interpretations?cursor=zzz` | **400** | `invalid_cursor` | 同一套游标编解码 |
| 24 | `GET /experiences/<不存在>/interpretations` | **404** | `not_found` | 先判经历存在 |
| 25 | `PUT /interpretations/{id}` | **405** | `method_not_allowed` | 解释也不可改（不是 404） |

### 3.4 完整性（服务端数据坏了）

| # | 请求 | 状态码 | `error` | 说明 |
|---|---|---|---|---|
| 26 | `POST /interpretations`（原文被篡改） | **500** | `data_integrity_error` | **拒绝基于坏原文生成解释** |
| 27 | `GET /experiences/{id}`（原文被篡改） | **500** | `data_integrity_error` | Phase 1 行为，未变 |
| 28 | `GET /interpretations/{id}`（**解释**内容被篡改） | **500** | `data_integrity_error` | 2026-11-23 新增（原先会 200 原样返回） |
| 29 | `GET /experiences/{id}/interpretations`（页内有被篡改的解释） | **500** | `data_integrity_error` | 同上；读也要验 |
| 30 | `GET /experiences/{id}/interpretation`（head 指向别的经历的解释） | **500** | `data_integrity_error` | 只能由外部写库构造；服务层兜底，DB 级约束待 schema v3 |

> 第 26 项是 Phase 2 的一个重要设计点：**发现原文可疑时，宁可不解释**，
> 也不生成一条无法溯源的解释。响应体含 `{message, sequence, id}`，**不回显被篡改的内容**。

---

## 四、没有使用的状态码（以及为什么）

| 码 | 为什么不用 |
|---|---|
| `409 Conflict` | 没有任何"并发冲突"语义：解释是追加的，撞车最多是"多一版"，不是冲突 |
| `410 Gone` | 没有"曾经存在、现已删除"的语义（我们从不删除） |
| `501 Not Implemented` | 405 更准确：这些方法**被明确禁止**，不是"还没做" |
| `503` | 无外部依赖；数据库忙由 SQLite 的 `busy_timeout` 吸收（5 s）后再落到 500 |

> 唯一可能的 503 场景（数据库文件不可写）当前映射为 **500 `error`**：
> `/health` 会诚实报 `db_write_status=readonly`，但业务端点没有专门的 503。
> 这是一处可以改进的地方，**未做**，记在这里以免被误认为已覆盖。

---

## 五、复现

```powershell
$env:PYTHONPATH = 'D:\LivingMemory\.tooling\site'
cd D:\LivingMemory
& .\.venv\Scripts\python.exe .tooling\probe-error-matrix.py
```

输出就是本文件第三节的原始数据（26 个用例，按顺序）。

---

## 六、与测试的对应

| 本文档 | 测试 |
|---|---|
| §3.1 #1–#3 | `tests/test_validation.py`、`tests/test_phase1_contract_frozen.py::test_group8_*` |
| §3.1 #4–#8 | `tests/test_cursor_bounds.py`、`.../test_group6_*` |
| §3.1 #9–#10 | `tests/test_phase1_contract_frozen.py::test_group4_*` |
| §3.2 #11–#17 | `tests/test_phase2_interpretation.py::test_create_rejects_*`、`test_rule_generator_rejects_*` 等 |
| §3.3 #18–#25 | `tests/test_phase2_interpretation.py`（读取与分页用例） |
| §3.4 #26–#27 | `tests/test_phase2_contract.py::test_generate_refuses_tampered_experience`、`tests/test_integrity.py` |
