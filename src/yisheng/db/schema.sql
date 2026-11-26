-- 忆生 (Living Memory) — Schema
-- ---------------------------------------------------------------------------
-- 契约自证：本文件中的**应用自定义表**恰好四张。
--   1. schema_version      —— 数据库结构版本
--   2. experiences         —— 原始经历（append-only，不可修改）
--   3. interpretations     —— 每一次解释的历史（append-only，写入即定稿）
--   4. interpretation_heads —— "当前解释"指针的历史（append-only）
-- 任何新表的加入都构成一次契约变更，必须显式批准。
-- tests/test_schema_contract.py 用 sqlite_master 断言这一点。
--
-- 全库没有任何 UPDATE / DELETE 路径：
--   * "当前解释" = 某经历最新的一条 head 记录；
--   * 旧解释的 superseded 状态 = 它不是最新 head（推导，不存储）；
--   * stale 状态 = experience_sha256 与原文当前哈希不符（读取时推导，不存储）。
--
-- 版本历史：
--   v1（Phase 1）两张表
--   v2（Phase 2）新增 interpretations / interpretation_heads
--   v3（Phase 2B）解释表支持 generator_kind='llm'、新增 generator_meta、
--                  并为 heads 增加"必须指向同一经历"的复合外键
--                  迁移脚本：db/migrations/0003_interpretations_llm_and_fk.sql
-- ---------------------------------------------------------------------------

-- 契约 3：内部序号。AUTOINCREMENT 的真实保证（勿夸大）：
--   ✅ 已提交记录用过的序号，后续提交不会重新使用
--   ✅ 允许出现序号空洞
--   ❌ 回滚事务占用的序号可能被复用（sqlite_sequence 随事务回滚而恢复）
--   ❌ 不保证序号连续
-- 因此 sequence 只承担内部排序与分页职责；永久身份由 id(UUID v4) 承担。
-- 另注：本表会令 SQLite 自动创建内部表 sqlite_sequence，它不属于应用表集合。
CREATE TABLE IF NOT EXISTS experiences (
    sequence       INTEGER PRIMARY KEY AUTOINCREMENT,

    -- 契约 1：永久身份。UUID v4，写入后永不改变，全系统引用原始经历的统一标识。
    id             TEXT    NOT NULL UNIQUE,

    -- 契约 4：时间双轨（均为 UTC ISO8601，格式 YYYY-MM-DDTHH:MM:SS.ffffff+00:00）
    recorded_at    TEXT    NOT NULL,   -- 系统写入时刻；服务端生成，客户端不可指定
    occurred_at    TEXT,               -- 经历实际发生时刻；可选，客户端须带时区

    -- 原始内容（原样存储，不解释、不摘要）
    content        TEXT    NOT NULL,
    source         TEXT,
    context        TEXT,
    outcome        TEXT,

    -- 客户端提交的**原始字符串**：服务端不解析、不校验内部结构、不建索引。
    -- 即使内容看起来像 JSON，也只当普通文本存取，绝不 json.loads。
    metadata       TEXT,

    -- 完整性：仅针对 content 字段的 SHA-256。
    -- 能检测「内容与摘要不一致」，但不能阻止数据库被修改；
    -- 若攻击者同时改写 content 与 content_sha256，普通 SHA-256 无法证明未被篡改。
    content_sha256 TEXT    NOT NULL,

    CHECK (length(content) > 0),
    CHECK (recorded_at IS NOT NULL)
);

-- 契约 3：列表查询按 sequence DESC 排序，键集游标翻页。
CREATE INDEX IF NOT EXISTS idx_exp_sequence_desc
    ON experiences (sequence DESC);

-- 便于按记录时间做人工排查（不改变排序契约）。
CREATE INDEX IF NOT EXISTS idx_exp_recorded_at
    ON experiences (recorded_at);

-- ---------------------------------------------------------------------------
-- 结构版本
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS schema_version (
    version    INTEGER NOT NULL PRIMARY KEY,
    applied_at TEXT    NOT NULL
);

-- ---------------------------------------------------------------------------
-- Phase 2：解释的历史（append-only）
--
-- 为什么不是"一条经历一行、随时覆盖"：
--   第 82–88 轮决议已明确「不同版本的解释应保留各自的历史记录，而不是直接覆盖旧版本」。
--   因此每一次解释都是一行新记录，写入即定稿；"重新解释"= 再写一行。
--
-- 为什么没有 status 列：
--   * superseded —— 由 interpretation_heads 推导（不是最新 head 就是被取代）；
--   * stale      —— 由 experience_sha256 与原文当前哈希比对推导。
--   两者若存成列，就必须 UPDATE 才能保持正确 —— 那会破坏"全库无 UPDATE"。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS interpretations (
    sequence          INTEGER PRIMARY KEY AUTOINCREMENT,

    id                TEXT    NOT NULL UNIQUE,       -- UUID v4，永久身份
    experience_id     TEXT    NOT NULL REFERENCES experiences(id),

    -- 生成这条解释时看到的原文哈希。原文后来变了，这条解释就是 stale（推导，不存列）。
    experience_sha256 TEXT    NOT NULL,

    content           TEXT    NOT NULL,              -- 解释正文（rule 生成器产出结构化 JSON）
    content_sha256    TEXT    NOT NULL,              -- 防篡改，算法同 Phase 1

    generator_kind    TEXT    NOT NULL,              -- 'rule' | 'manual' | 'llm'
    generator_version TEXT    NOT NULL,              -- 改了生成器就必须改版本号
    generator_params  TEXT    NOT NULL,              -- **调用方**提供的审计附注：原样存，不解析
    generator_meta    TEXT    NOT NULL DEFAULT '{}', -- **服务端**记录的溯源：模型/采样/输入区间

    recorded_at       TEXT    NOT NULL,              -- 系统生成，客户端不可指定

    CHECK (length(content) > 0),
    CHECK (generator_kind IN ('rule', 'manual', 'llm')),

    -- v3：为 interpretation_heads 的复合外键提供父键（保证 head 指向同一经历）
    UNIQUE (experience_id, id)
);

CREATE INDEX IF NOT EXISTS idx_interp_sequence_desc
    ON interpretations (sequence DESC);

CREATE INDEX IF NOT EXISTS idx_interp_experience
    ON interpretations (experience_id, sequence DESC);

-- ---------------------------------------------------------------------------
-- Phase 2："当前解释"指针的**历史**（append-only）
--
-- 不使用 experience_id 作主键 + UPDATE 的做法：那需要 UPDATE，且会丢掉"换过几次"。
-- 这里每次换 head 追加一行；当前 head = 该经历 sequence 最大的一行。
-- UNIQUE(interpretation_id) 保证一条解释最多当过一次 head。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS interpretation_heads (
    sequence          INTEGER PRIMARY KEY AUTOINCREMENT,

    experience_id     TEXT    NOT NULL,
    interpretation_id TEXT    NOT NULL UNIQUE,
    set_at            TEXT    NOT NULL,

    FOREIGN KEY (experience_id) REFERENCES experiences(id),

    -- v3：关键约束——head 指向的解释必须属于**这条**经历。
    -- 没有它时，外部直接写库可以构造"经历 A 的当前解释其实是 B 的解释"。
    FOREIGN KEY (experience_id, interpretation_id)
        REFERENCES interpretations (experience_id, id)
);

CREATE INDEX IF NOT EXISTS idx_head_experience
    ON interpretation_heads (experience_id, sequence DESC);
