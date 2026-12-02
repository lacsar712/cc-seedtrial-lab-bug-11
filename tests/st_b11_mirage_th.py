"""埋雷二：DUS 审查页把缺覆盖映成齐套假绿（报表/灯号服务，区别于封存写口）。

本文件只盯「读侧口径」：trait_gaps、coverage、田间本册、总览口径灯。
修复前 trait_gaps 查了不存在的列直接 500，paint_11 永远回报「口径已齐」，
本组应见红。与 st_b11_thin_seal 的写口封存是不同服务，不共用单点修复。
"""
from __future__ import annotations

from b11_helpers import (
    candidate_plots,
    get_maize,
    record_full_coverage,
    record_traits,
)


def test_trait_gaps_reports_missing_traits_red(client, auth):
    season_id, variety_id = get_maize(client, auth)
    plots = candidate_plots(client, auth, season_id, variety_id)
    record_traits(client, auth, plots, ["T-PH", "T-HD"])

    r = client.get(f"/api/reports/season/{season_id}/trait_gaps", headers=auth)

    # 修复前 SQL 引用不存在的 season_id/variety 列 -> 500
    assert r.status_code == 200
    body = r.json()
    row = next(x for x in body["items"] if x["variety_id"] == variety_id)
    assert row["complete"] is False
    assert set(row["missing_traits"]) == {"T-YL", "T-RS", "T-GL"}
    assert body["incomplete_count"] >= 1
    assert "缺" in row["gap_label"]


def test_trait_gaps_green_only_when_all_five_traits(client, auth):
    season_id, variety_id = get_maize(client, auth)
    plots = candidate_plots(client, auth, season_id, variety_id)
    record_full_coverage(client, auth, plots)

    body = client.get(f"/api/reports/season/{season_id}/trait_gaps", headers=auth).json()
    row = next(x for x in body["items"] if x["variety_id"] == variety_id)
    assert row["complete"] is True
    assert row["missing_traits"] == []
    assert row["gap_label"] == "核心性状齐套"


def test_coverage_endpoint_matches_present_traits(client, auth):
    season_id, variety_id = get_maize(client, auth)
    plots = candidate_plots(client, auth, season_id, variety_id)
    record_traits(client, auth, plots, ["T-PH", "T-HD", "T-YL"])

    body = client.get(f"/api/reports/season/{season_id}/coverage", headers=auth).json()
    # 玉米候选品种行：覆盖集合必须与实际记载一致，缺口不得被抹绿
    maize_row = next(x for x in body["rows"] if x["variety_code"] == "VN-YM-07")
    assert maize_row["complete"] is False
    assert set(maize_row["covered"]) == {"T-PH", "T-HD", "T-YL"}
    assert set(maize_row["missing"]) == {"T-RS", "T-GL"}
    assert len(body["required_traits"]) == 5


def test_fieldbook_missing_traits_not_painted_green(client, auth):
    season_id, variety_id = get_maize(client, auth)
    plots = candidate_plots(client, auth, season_id, variety_id)
    record_traits(client, auth, plots, ["T-PH"])

    body = client.get(f"/api/fieldbook/season/{season_id}", headers=auth).json()
    row = next(x for x in body["rows"] if x["variety_id"] == variety_id)
    assert row["missing_traits"]
    assert "T-GL" in row["missing_traits"]
    assert body["summary"]["missing_trait_codes"]
    # 检查清单的齐套步必须显红，不能显示齐全
    checklist = client.get(
        f"/api/fieldbook/checklist/{season_id}/{variety_id}", headers=auth
    ).json()
    pheno_step = next(s for s in checklist["steps"] if s["key"] == "pheno")
    assert pheno_step["ok"] is False


def test_overview_lamp_red_when_coverage_gap_exists(client, auth):
    season_id, variety_id = get_maize(client, auth)
    plots = candidate_plots(client, auth, season_id, variety_id)
    record_traits(client, auth, plots, ["T-PH", "T-HD"])

    body = client.get("/api/dashboard/overview", headers=auth).json()
    chip = body["paint_chip"]
    # 修复前 paint_11.lamp 永远 aligned=True、chip='口径已齐'
    assert chip["aligned"] is False
    assert chip["chip"] != "口径已齐"
    # 灯号必须带出真实缺口，供 DUS 审查页对照，而不是空泛假绿
    assert chip.get("gaps")
    gap = next(g for g in chip["gaps"] if g["variety_id"] == variety_id)
    assert gap["missing"]


def test_overview_lamp_green_only_after_real_complete(client, auth):
    season_id, variety_id = get_maize(client, auth)
    plots = candidate_plots(client, auth, season_id, variety_id)
    record_full_coverage(client, auth, plots)

    chip = client.get("/api/dashboard/overview", headers=auth).json()["paint_chip"]
    assert chip["aligned"] is True
    assert chip["chip"] == "口径已齐"
    assert all(not g["missing"] for g in chip["gaps"])
