-- 0003：解释表重建 —— 支持 generator_kind='llm'、新增 generator_meta、
--       并为 interpretation_heads 增加"必须指向同一经历"的复合外键。
--
-- 适用：schema_version = 2 的库（v1 及空库直接由 schema.sql 建成 v3，不走本脚本）
-- 执行者：src/yisheng/db/migrate.py::_migrate_v2_to_v3
-- 批准依据：docs/Phase2B-契约变更申请-20261123.md（C1/C2/C3）、
--           docs/Phase2B-schema-v3-迁移方案-20261123.md
--
-- 为什么必须重建：SQLite 无法 ALTER 一个 CHECK 约束，也无法把单列外键改成复合外键。
-- 官方推荐流程（https://sqlite.org/lang_altertable.html#otheralter）：
--   关外键 → BEGIN → 建新表 → 拷数据 → 删旧表 → 改名 → 重建索引 → 校验 → COMMIT
--
-- 注意：PRAGMA foreign_keys 在事务内是空操作，所以必须在 BEGIN 之前设置。

PRAGMA foreign_keys = OFF;

BEGIN IMMEDIATE;

-- ---------------------------------------------------------------------------
-- 1) interpretations
-- ---------------------------------------------------------------------------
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
SELECT
    sequence, id, experience_id, experience_sha256, content, content_sha256,
    generator_kind, generator_version, generator_params, recorded_at
FROM interpretations;

DROP TABLE interpretations;
ALTER TABLE interpretations__v3 RENAME TO interpretations;

CREATE INDEX IF NOT EXISTS idx_interp_sequence_desc ON interpretations (sequence DESC);
CREATE INDEX IF NOT EXISTS idx_interp_experience     ON interpretations (experience_id, sequence DESC);

-- ---------------------------------------------------------------------------
-- 2) interpretation_heads
-- ---------------------------------------------------------------------------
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
