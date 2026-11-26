"""P2-5：极端时间值。

`datetime` 的可表示范围约为公元 1 年 ~ 9999 年。UTC 换算可能把时间推到这个
范围之外，此时 ``astimezone()`` 会抛 ``OverflowError`` —— 若不处理，真实服务上
就是 **HTTP 500**。

本文件钉住三件事：
  1. 范围内的极端值（0001-01-01Z / 9999-12-31Z）必须能存能取；
  2. 换算后越界的值必须返回 **400**，不是 500；
  3. 越界判断不能误伤范围内的时间。
"""

from __future__ import annotations

import pytest


# ---------------------------------------------------------------- 范围内：必须接受

def test_year_1_utc_accepted(client):
    created = client.post(
        "/observe", json={"content": "公元 1 年", "occurred_at": "0001-01-01T00:00:00+00:00"}
    )
    assert created.status_code == 201
    detail = client.get(f"/experiences/{created.json()['id']}").json()
    assert detail["occurred_at"] == "0001-01-01T00:00:00.000000+00:00"


def test_year_9999_utc_accepted(client):
    created = client.post(
        "/observe", json={"content": "9999 年末", "occurred_at": "9999-12-31T23:59:59+00:00"}
    )
    assert created.status_code == 201
    detail = client.get(f"/experiences/{created.json()['id']}").json()
    assert detail["occurred_at"] == "9999-12-31T23:59:59.000000+00:00"


def test_year_1_with_positive_offset_stays_in_range(client):
    """0001-01-01T08:00+08:00 → UTC 0001-01-01T00:00Z，仍在范围内。"""
    created = client.post(
        "/observe",
        json={"content": "边界内", "occurred_at": "0001-01-01T08:00:00+08:00"},
    )
    assert created.status_code == 201
    detail = client.get(f"/experiences/{created.json()['id']}").json()
    assert detail["occurred_at"] == "0001-01-01T00:00:00.000000+00:00"


# ---------------------------------------------------------------- 换算越界：必须 400

@pytest.mark.parametrize(
    ("label", "timestamp"),
    [
        # 低端越界：正偏移会把 UTC 往前推，落到公元前（datetime 无法表示）
        ("公元 1 年 +08:00（UTC 落到公元 0 年）", "0001-01-01T00:00:00+08:00"),
        ("公元 1 年 +01:00（UTC 落到公元 0 年）", "0001-01-01T00:00:00+01:00"),
        # 高端越界：负偏移会把 UTC 往后推，落到 10000 年
        ("9999 年末 -08:00（UTC 落到 10000 年）", "9999-12-31T23:59:59-08:00"),
        ("9999 年末 -01:00（UTC 落到 10000 年）", "9999-12-31T23:59:59-01:00"),
    ],
)
def test_utc_overflow_returns_400_not_500(client, label, timestamp):
    """换算到 UTC 后越界：必须是 400，不能是 500。"""
    r = client.post("/observe", json={"content": "x", "occurred_at": timestamp})
    assert r.status_code == 400, f"{label} 应返回 400，实际 {r.status_code}"
    body = r.json()
    assert body["error"] == "invalid_occurred_at"
    assert "范围" in body["detail"]


@pytest.mark.parametrize(
    ("label", "timestamp", "expected_utc"),
    [
        # 反向对照：负偏移会让 UTC 往后走，仍在范围内 —— 不能被误判为越界
        ("公元 1 年 -01:00", "0001-01-01T00:00:00-01:00", "0001-01-01T01:00:00.000000+00:00"),
        ("9999 年末 +08:00", "9999-12-31T23:59:59+08:00", "9999-12-31T15:59:59.000000+00:00"),
    ],
)
def test_offset_that_stays_in_range_is_accepted(client, label, timestamp, expected_utc):
    """这些时间换算后仍在范围内，必须正常接受（防止过度拦截）。"""
    r = client.post("/observe", json={"content": "x", "occurred_at": timestamp})
    assert r.status_code == 201, f"{label} 应被接受，实际 {r.status_code}"
    detail = client.get(f"/experiences/{r.json()['id']}").json()
    assert detail["occurred_at"] == expected_utc


def test_utc_overflow_does_not_write_anything(client, conn):
    """越界输入必须整条拒绝，不能留下半截记录。"""
    from yisheng.db import repository

    before = repository.count_experiences(conn)
    r = client.post(
        "/observe", json={"content": "不该写入", "occurred_at": "9999-12-31T23:59:59-08:00"}
    )
    assert r.status_code == 400
    assert repository.count_experiences(conn) == before


# ---------------------------------------------------------------- 与排序契约的关系

def test_extreme_occurred_at_does_not_affect_sequence_order(client):
    """occurred_at 极端不影响排序：列表始终按 sequence DESC，不看时间。"""
    far_past = client.post(
        "/observe", json={"content": "很久以前", "occurred_at": "0001-01-01T00:00:00+00:00"}
    ).json()
    far_future = client.post(
        "/observe", json={"content": "很久以后", "occurred_at": "9999-12-31T23:59:59+00:00"}
    ).json()

    items = client.get("/experiences?limit=10").json()["items"]
    seqs = [x["sequence"] for x in items]
    assert seqs == sorted(seqs, reverse=True)
    # 后写入的（未来时间）排在前面，因为按 sequence 而非 occurred_at
    assert items[0]["id"] == far_future["id"]
    assert items[1]["id"] == far_past["id"]


def test_extreme_time_roundtrip_hash_and_content_intact(client):
    """极端时间不影响内容与哈希。"""
    content = "极端时间下的内容必须完好"
    created = client.post(
        "/observe", json={"content": content, "occurred_at": "0001-01-01T00:00:00+00:00"}
    ).json()
    detail = client.get(f"/experiences/{created['id']}").json()
    assert detail["content"] == content
    assert detail["content_sha256"] == __import__("hashlib").sha256(content.encode()).hexdigest()
