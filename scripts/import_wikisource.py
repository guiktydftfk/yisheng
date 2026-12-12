"""导入维基文库文本：正文进 experiences（P1），标题/作者进侧库 document_meta（F14）。

用法::

    python scripts/import_wikisource.py real/web/wikisource

设计约束：
* 不修改 `experiences`（P1 冻结）；
* 元数据是派生物，可整表删除后重导入；
* 重复导入同一文件不会重复建经历（按内容哈希判断）。
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yisheng.db.connection import connect  # noqa: E402
from yisheng.db.migrate import init_db  # noqa: E402
from yisheng.services import experience_service  # noqa: E402
from yisheng.system import doc_meta, sql as store_sql, store  # noqa: E402


def body_of(raw: str) -> str:
    return raw.split("\n\n", 1)[-1].strip()


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("用法: python scripts/import_wikisource.py <目录>")
        return 2
    root = Path(argv[1])
    if not root.is_dir():
        print(f"目录不存在: {root}")
        return 2

    init_db()
    conn = connect()
    sysconn = store.connect()
    imported = 0
    skipped = 0
    try:
        for path in sorted(root.glob("*.txt")):
            raw = path.read_text(encoding="utf-8")
            body = body_of(raw)
            digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
            found = conn.execute(store_sql.get("exp.id_by_content_sha"), {"sha": digest}).fetchone()
            if found is not None:
                experience_id = found["id"]
                skipped += 1
            else:
                row = experience_service.record_experience(conn, content=body, source="wikisource")
                experience_id = row["id"]
                imported += 1
            meta = doc_meta.parse_header(raw)
            doc_meta.set_meta(
                sysconn,
                experience_id,
                title=meta.get("title"),
                author=meta.get("author"),
                source=str(path),
            )
            print(f"  {meta.get('title') or path.stem:<10} -> {experience_id[:8]}")
        print(f"\n  新导入 {imported} 篇，已存在 {skipped} 篇")
    finally:
        sysconn.close()
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
