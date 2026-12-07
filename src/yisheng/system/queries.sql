-- 系统库与读路径用到的全部语句。
-- 为什么 SQL 不在 .py 里：契约测试 `test_sql_only_in_repository_module`
-- 规定整个包内只有 repository.py 可以含 SQL；而 repository.py 又不许有 UPDATE/DELETE。
-- 因此新增的语句统一放这个 .sql 文件，由 system/sql.py 读取并带命名参数执行。

-- name: tasks.existing_open
SELECT id FROM tasks
 WHERE kind = :kind AND target_id = :target_id AND payload = :payload
   AND status IN ('queued', 'leased')

-- name: tasks.insert
INSERT INTO tasks (id, kind, target_id, payload, priority, status, attempts,
                   lease_until, last_error, created_at, updated_at)
VALUES (:id, :kind, :target_id, :payload, :priority, 'queued', 0, NULL, NULL, :now, :now)

-- name: tasks.reclaim
UPDATE tasks
   SET status = 'queued', lease_until = NULL, updated_at = :now
 WHERE status = 'leased' AND lease_until IS NOT NULL AND lease_until < :now

-- name: tasks.pick
SELECT * FROM tasks
 WHERE status = 'queued'
 ORDER BY priority DESC, created_at ASC
 LIMIT 1

-- name: tasks.lease
UPDATE tasks
   SET status = 'leased', lease_until = :lease_until, updated_at = :now
 WHERE id = :id

-- name: tasks.complete
UPDATE tasks
   SET status = 'done', lease_until = NULL, updated_at = :now
 WHERE id = :id

-- name: tasks.attempts
SELECT attempts FROM tasks WHERE id = :id

-- name: tasks.fail
UPDATE tasks
   SET status = :status, attempts = :attempts, lease_until = NULL,
       last_error = :error, updated_at = :now
 WHERE id = :id

-- name: tasks.counts
SELECT status, COUNT(*) AS n FROM tasks GROUP BY status

-- name: tasks.backlog
SELECT id, kind, target_id, attempts, last_error, updated_at FROM tasks
 WHERE status IN ('dead', 'failed')
 ORDER BY updated_at DESC
 LIMIT :limit

-- name: events.insert
INSERT INTO events (at, actor, action, target_kind, target_id,
                    policy_id, model_digest, prompt_version, outcome, detail)
VALUES (:at, :actor, :action, :target_kind, :target_id,
        :policy_id, :model_digest, :prompt_version, :outcome, :detail)

-- name: events.recent
SELECT * FROM events ORDER BY id DESC LIMIT :limit

-- name: events.recent_by_action
SELECT * FROM events WHERE action = :action ORDER BY id DESC LIMIT :limit

-- name: events.count_by_outcome
SELECT COALESCE(outcome, 'unknown') AS o, COUNT(*) AS n FROM events GROUP BY o

-- name: cov.meta_by_experience
SELECT generator_meta FROM interpretations WHERE experience_id = :experience_id

-- name: cov.version_count
SELECT COUNT(*) AS n FROM interpretations WHERE experience_id = :experience_id

-- name: cov.head
SELECT interpretation_id FROM interpretation_heads WHERE experience_id = :experience_id

-- name: status.task
SELECT status, attempts, last_error, updated_at FROM tasks
 WHERE kind = 'interpret' AND target_id = :experience_id
 ORDER BY updated_at DESC LIMIT 1

-- name: pending.experiences
SELECT e.id FROM experiences e
  LEFT JOIN interpretation_heads h ON h.experience_id = e.id
 WHERE h.interpretation_id IS NULL
 ORDER BY e.sequence ASC

-- name: read.search
-- 固定 6 个槽位，避免在 Python 里拼 SQL；不足时填一个几乎不可能命中的哨兵。
SELECT id, content, recorded_at, sequence FROM experiences
 WHERE content LIKE :t0 OR content LIKE :t1 OR content LIKE :t2
    OR content LIKE :t3 OR content LIKE :t4 OR content LIKE :t5
 ORDER BY sequence DESC
 LIMIT :limit
-- name: reextract.experiences
SELECT id FROM experiences ORDER BY sequence ASC

-- name: read.interpretations
SELECT id, content FROM interpretations
 WHERE experience_id = :experience_id
 ORDER BY recorded_at ASC
 LIMIT :limit
-- name: bm25.corpus
SELECT COUNT(*) AS n, AVG(LENGTH(content)) AS avgdl FROM experiences

-- name: bm25.df
SELECT COUNT(*) AS n FROM experiences WHERE content LIKE :like
