-- 系统库结构（任务队列 / 元记忆事件 / 策略 / 快照）。
-- 与主库完全分离：主库的表集合被冻结测试写死，这里是新增的独立文件。

CREATE TABLE IF NOT EXISTS tasks (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    target_id   TEXT NOT NULL,
    payload     TEXT,
    priority    INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL,
    attempts    INTEGER NOT NULL DEFAULT 0,
    lease_until TEXT,
    last_error  TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_status_pri ON tasks(status, priority DESC, created_at);

-- 幂等：同一 (kind, target_id, payload) 同时只允许一条未完成任务。
-- 注意 payload 必须参与唯一键——否则同一条经历的不同窗口会被当成重复任务。
DROP INDEX IF EXISTS idx_tasks_open;
CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_open ON tasks(kind, target_id, payload)
    WHERE status IN ('queued', 'leased');

CREATE TABLE IF NOT EXISTS events (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    at             TEXT NOT NULL,
    actor          TEXT NOT NULL,
    action         TEXT NOT NULL,
    target_kind    TEXT,
    target_id      TEXT,
    policy_id      TEXT,
    model_digest   TEXT,
    prompt_version TEXT,
    outcome        TEXT,
    detail         TEXT
);

CREATE INDEX IF NOT EXISTS idx_events_action_at ON events(action, at);

CREATE TABLE IF NOT EXISTS policies (
    id             TEXT PRIMARY KEY,
    label          TEXT NOT NULL,
    model_digest   TEXT,
    prompt_version TEXT NOT NULL,
    capacity_min   INTEGER,
    capacity_max   INTEGER,
    window_chars   INTEGER,
    overlap_chars  INTEGER,
    drop_ratio_max REAL,
    chunking       INTEGER NOT NULL DEFAULT 0,
    dedupe_policy  TEXT NOT NULL DEFAULT 'none',
    merge_capacity_max INTEGER,
    experimental   INTEGER NOT NULL DEFAULT 1,
    schedule_json  TEXT,
    notes          TEXT,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS snapshots (
    id             TEXT PRIMARY KEY,
    label          TEXT,
    db_path        TEXT NOT NULL,
    event_seq      INTEGER NOT NULL,
    head_map       TEXT NOT NULL,
    model_digest   TEXT,
    prompt_version TEXT,
    policy_config  TEXT,
    created_at     TEXT NOT NULL
);
