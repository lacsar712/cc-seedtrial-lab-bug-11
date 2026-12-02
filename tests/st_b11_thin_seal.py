"""埋雷一：覆盖不足仍 formal 封存（修册正确性钉在落库，甲路径）。

所有断言围绕「覆盖未齐 → 封存事务失败 → dus_reviews 无新封存戳、
正式证表零增；齐套 → 同事务盖戳成功」。
修复前 seal_dus 把覆盖校验结果赋给 `_` 丢弃，本组应见红。
"""
from __future__ import annotations

import pytest

from b11_helpers import (
    candidate_plots,
    formal_count,
    get_maize,
    make_review,
    record_full_coverage,
    record_traits,
    seal,
)


def _sealed_rows(client, auth, season_id: int, variety_id: int) -> list[dict]:
    items = client.get("/api/dus", headers=auth).json()["items"]
    return [
        d
        for d in items
        if d["season_id"] == season_id and d["variety_id"] == variety_id and d["status"] == "sealed"
    ]


def test_thin_coverage_seal_rejected_and_no_stamp(client, auth):
    season_id, variety_id = get_maize(client, auth)
    plots = candidate_plots(client, auth, season_id, variety_id)
    # 只记 2 种性状：行数可能够，但核心性状种类未齐（需 5 种齐套）
    record_traits(client, auth, plots, ["T-PH", "T-HD"])
    dus_id = make_review(client, auth, season_id, variety_id)

    r = seal(client, auth, dus_id)

    assert r.status_code == 409
    # 落库核对：无新封存戳，状态仍为 reviewing
    assert _sealed_rows(client, auth, season_id, variety_id) == []
    review = next(
        d for d in client.get("/api/dus", headers=auth).json()["items"] if d["id"] == dus_id
    )
    assert review["status"] == "reviewing"
    assert review["sealed_at"] is None
    # 无正式封存则正式证册必须零增
    assert formal_count(client, auth, season_id, variety_id) == 0


def test_formal_cert_impossible_after_thin_seal_blocked(client, auth):
    season_id, variety_id = get_maize(client, auth)
    plots = candidate_plots(client, auth, season_id, variety_id)
    record_traits(client, auth, plots, ["T-PH", "T-HD", "T-YL"])
    dus_id = make_review(client, auth, season_id, variety_id)
    blocked = seal(client, auth, dus_id)
    assert blocked.status_code == 409

    # 旁门一：直接正式发证必须被「无已封存 DUS」挡住，正式表零增
    direct = client.post(
        "/api/certificates/post_formal",
        headers=auth,
        json={"season_id": season_id, "variety_id": variety_id, "conclusion": "强行发证"},
    )
    assert direct.status_code == 409
    assert formal_count(client, auth, season_id, variety_id) == 0

    # 旁门二：影子草案升正同样必须被挡住，升正前正式区零改
    draft = client.post(
        "/api/certificates/draft",
        headers=auth,
        json={"season_id": season_id, "variety_id": variety_id, "conclusion": "先落影子"},
    )
    assert draft.status_code == 200
    promote = client.post(
        "/api/certificates/promote",
        headers=auth,
        json={"season_id": season_id, "variety_id": variety_id},
    )
    assert promote.status_code == 409
    assert formal_count(client, auth, season_id, variety_id) == 0


def test_full_coverage_seal_then_formal_same_chain(client, auth):
    season_id, variety_id = get_maize(client, auth)
    plots = candidate_plots(client, auth, season_id, variety_id)
    record_full_coverage(client, auth, plots)
    dus_id = make_review(client, auth, season_id, variety_id)

    r = seal(client, auth, dus_id)

    assert r.status_code == 200
    assert r.json()["status"] == "sealed"
    sealed = _sealed_rows(client, auth, season_id, variety_id)
    assert len(sealed) == 1 and sealed[0]["sealed_at"]
    formal = client.post(
        "/api/certificates/post_formal",
        headers=auth,
        json={"season_id": season_id, "variety_id": variety_id, "conclusion": "齐套审定通过"},
    )
    assert formal.status_code == 200
    assert formal_count(client, auth, season_id, variety_id) == 1


def test_seal_idempotent_after_block_no_partial_audit(client, auth):
    season_id, variety_id = get_maize(client, auth)
    plots = candidate_plots(client, auth, season_id, variety_id)
    record_traits(client, auth, plots, ["T-PH"])
    dus_id = make_review(client, auth, season_id, variety_id)

    first = seal(client, auth, dus_id)
    second = seal(client, auth, dus_id)
    assert first.status_code == 409 and second.status_code == 409
    assert _sealed_rows(client, auth, season_id, variety_id) == []
    # 失败事务不得留下「封存DUS」成功痕
    actions = [a["action"] for a in client.get("/api/audit/logs?limit=300", headers=auth).json()["items"]]
    assert "封存DUS" not in actions


@pytest.mark.parametrize(
    "traits,expect_blocked",
    [
        (["T-PH"], True),
        (["T-PH", "T-HD"], True),
        (["T-PH", "T-HD", "T-YL"], True),
        (["T-PH", "T-HD", "T-YL", "T-RS"], True),
        (["T-PH", "T-HD", "T-YL", "T-RS", "T-GL"], False),
    ],
)
def test_trait_kind_matrix_seal_gate(client, auth, traits, expect_blocked):
    season_id, variety_id = get_maize(client, auth)
    plots = candidate_plots(client, auth, season_id, variety_id)
    record_traits(client, auth, plots, traits)
    dus_id = make_review(client, auth, season_id, variety_id)

    r = seal(client, auth, dus_id)

    if expect_blocked:
        assert r.status_code == 409
        assert _sealed_rows(client, auth, season_id, variety_id) == []
    else:
        assert r.status_code == 200
        assert len(_sealed_rows(client, auth, season_id, variety_id)) == 1
