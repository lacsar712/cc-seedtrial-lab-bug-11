"""seedtrial-bugfix-11 三个埋雷测试共享的建数据小助手。

仅测试目录内部使用：围绕玉米季（种子数据无预置性状记载）构造
「覆盖不足 / 覆盖齐套」两套数据，避免与水稻季预置数据互相干扰。
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from models import TRAIT_CODES

# 与种子数据对齐的玉米季与候选玉米品种
MAIZE_SEASON_CODE = "SQ-2025B"
MAIZE_VARIETY_CODE = "VN-YM-07"
# 合法性状取值（落在 phenotype_plausible 区间内）
LEGAL_VALUES = {
    "T-PH": 120.0,
    "T-HD": 95.0,
    "T-YL": 520.0,
    "T-RS": 3.0,
    "T-GL": 2.0,
}
PASS_PILLARS = {"specificity": 0.9, "uniformity": 0.88, "stability": 0.82}


def get_maize(client: TestClient, headers: dict) -> tuple[int, int]:
    seasons = client.get("/api/trials/seasons", headers=headers).json()["items"]
    season_id = next(s["id"] for s in seasons if s["code"] == MAIZE_SEASON_CODE)
    varieties = client.get("/api/trials/varieties", headers=headers).json()["items"]
    variety_id = next(v["id"] for v in varieties if v["code"] == MAIZE_VARIETY_CODE)
    return season_id, variety_id


def candidate_plots(client: TestClient, headers: dict, season_id: int, variety_id: int) -> list[int]:
    varieties = client.get("/api/trials/varieties", headers=headers).json()["items"]
    code = next(v["code"] for v in varieties if v["id"] == variety_id)
    rows = client.get(f"/api/plots?season_id={season_id}", headers=headers).json()["items"]
    return [p["id"] for p in rows if p["variety_code"] == code and p["plot_role"] == "candidate"]


def record_traits(
    client: TestClient,
    headers: dict,
    plot_ids: list[int],
    trait_codes,
) -> None:
    for pid in plot_ids:
        for code in trait_codes:
            r = client.post(
                "/api/phenotypes",
                headers=headers,
                json={"plot_id": pid, "trait_code": code, "value_num": LEGAL_VALUES[code]},
            )
            assert r.status_code == 200, r.text


def record_full_coverage(client: TestClient, headers: dict, plot_ids: list[int]) -> None:
    record_traits(client, headers, plot_ids, list(TRAIT_CODES))


def make_review(client: TestClient, headers: dict, season_id: int, variety_id: int) -> int:
    r = client.post(
        "/api/dus/reviews",
        headers=headers,
        json={"season_id": season_id, "variety_id": variety_id, **PASS_PILLARS},
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def seal(client: TestClient, headers: dict, dus_id: int):
    return client.post(f"/api/dus/{dus_id}/seal", headers=headers)


def formal_count(client: TestClient, headers: dict, season_id: int, variety_id: int) -> int:
    rows = client.get("/api/certificates", headers=headers).json()["items"]
    return sum(
        1
        for c in rows
        if c["season_id"] == season_id
        and c["variety_id"] == variety_id
        and c["cert_kind"] == "formal"
    )


def audit_actions(client: TestClient, headers: dict) -> list[dict]:
    return client.get("/api/audit/logs?limit=300", headers=headers).json()["items"]
