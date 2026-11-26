"""P1-3：``metadata`` 的长度上限。

为什么必须有上限：
    metadata 是"原样存储、不解析"的字符串。如果它没有长度上限，它就成了一条
    **绕过 content 上限**的后门 —— 有人可以把任意体积的数据塞进 metadata，
    使单行膨胀、拖慢 WAL 与分页，而 content 的 100,000 字符限制形同虚设。

契约（本轮新增，属契约变更 C8）：
    ``metadata`` 最多 100,000 → **10,000** 字符，超出返回 422。
    仍然不解析内容、不校验结构 —— 只限长度。
"""

from __future__ import annotations

import pytest

from yisheng import config


def test_metadata_limit_constant():
    assert config.MAX_METADATA_CHARS == 10_000
    assert config.MAX_METADATA_CHARS < config.MAX_CONTENT_CHARS


def test_metadata_exactly_limit_accepted(client):
    text = "m" * config.MAX_METADATA_CHARS
    r = client.post("/observe", json={"content": "x", "metadata": text})
    assert r.status_code == 201
    detail = client.get(f"/experiences/{r.json()['id']}").json()
    assert len(detail["metadata"]) == config.MAX_METADATA_CHARS
    assert detail["metadata"] == text


def test_metadata_over_limit_rejected(client):
    text = "m" * (config.MAX_METADATA_CHARS + 1)
    r = client.post("/observe", json={"content": "x", "metadata": text})
    assert r.status_code == 422
    assert r.json()["error"] == "validation_error"


def test_metadata_over_limit_not_stored(client, conn):
    from yisheng.db import repository

    before = repository.count_experiences(conn)
    client.post("/observe", json={"content": "x", "metadata": "m" * (config.MAX_METADATA_CHARS + 1)})
    assert repository.count_experiences(conn) == before


def test_metadata_cjk_limit_counts_characters(client):
    """上限按字符数：10,000 个汉字应被接受（字节数远大于 10,000）。"""
    text = "忆" * config.MAX_METADATA_CHARS
    assert len(text.encode("utf-8")) > config.MAX_METADATA_CHARS
    r = client.post("/observe", json={"content": "x", "metadata": text})
    assert r.status_code == 201


def test_metadata_close_to_limit_ok(client):
    r = client.post("/observe", json={"content": "x", "metadata": "m" * 9_999})
    assert r.status_code == 201


@pytest.mark.parametrize("size", [0, 1, 1_000, 9_000])
def test_metadata_various_sizes_ok(client, size):
    r = client.post("/observe", json={"content": "x", "metadata": "m" * size})
    assert r.status_code == 201
