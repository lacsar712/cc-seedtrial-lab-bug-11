"""埋雷矩阵：读侧覆盖口径的逐品种 × 逐性状契约（P6 压迫矩阵）。

本文件全部为只读断言，共享一次建库，避免为上百条参数各自重建 SQLite。
矩阵围绕同一事实源 season_rules.variety_coverage_facts：报表 coverage、
trait_gaps、田间本册、检查清单、总览灯号五处读口对同一品种必须同口径，
任一读口把缺口映成齐套即视为回归。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from models import TRAIT_CODES  # noqa: E402

_MUTEX_PREFIX = "覆盖封存互斥"


@pytest.fixture(scope="module")
def shared():
    import db as dbmod

    db_path = ROOT / "data" / "test_b11_matrix.db"
    if db_path.exists():
        db_path.unlink()
    dbmod.DB_PATH = db_path
    dbmod.init_db(force=True)
    import app as appmod

    with TestClient(appmod.app) as c:
        token = c.post(
            "/api/auth/login",
            json={"username": "dispatcher", "password": "seedtrial"},
        ).json()["token"]
        headers = {"Authorization": f"Bearer {token}"}
        seasons = c.get("/api/trials/seasons", headers=headers).json()["items"]
        entries = []
        for s in seasons:
            for v in c.get("/api/trials/varieties", headers=headers).json()["items"]:
                entries.append((s["id"], s["code"], v["id"], v["code"], v["crop"]))
        yield {"client": c, "headers": headers, "seasons": seasons, "entries": entries}


def _entry(shared, season_id, variety_id, variety_code):
    c, h = shared["client"], shared["headers"]
    gaps = c.get(f"/api/reports/season/{season_id}/trait_gaps", headers=h).json()
    cov = c.get(f"/api/reports/season/{season_id}/coverage", headers=h).json()
    book = c.get(f"/api/fieldbook/season/{season_id}", headers=h).json()
    checklist = c.get(
        f"/api/fieldbook/checklist/{season_id}/{variety_id}", headers=h
    ).json()
    g = next(x for x in gaps["items"] if x["variety_id"] == variety_id)
    cv = next(x for x in cov["rows"] if x["variety_code"] == variety_code)
    bk = next(x for x in book["rows"] if x["variety_id"] == variety_id)
    return g, cv, bk, checklist


# --- 维度 A：每个入试组合 × 每个核心性状，四读口缺口判定一致 ---
def pytest_generate_tests(metafunc):
    if "season_id" in metafunc.fixturenames and "variety_id" in metafunc.fixturenames:
        # 用静态种子目录的已知入试组合动态展开，仅注入该测试实际声明的形参
        combos = _seed_entry_combos()
        names = ["season_id", "season_code", "variety_id", "variety_code", "crop"]
        used = [n for n in names if n in metafunc.fixturenames]
        values = [[row[names.index(n)] for n in used] for row in combos]
        metafunc.parametrize(",".join(used), values, ids=[c[1] + "-" + c[3] for c in combos])


def _seed_entry_combos():
    """与 fixtures/seed_catalog.json 对齐的入试组合（id 从 1 起按建表顺序）。

    矩阵只取候选品种：coverage/trait_gaps 读口按 entry_role='candidate' 过滤，
    对照品种（CK）不在其候选口径内，由独立测试单独核对。
    """
    # SQ-2025A 水稻季 id=1：VN-RY-01(1) VN-RY-02(2)
    # SQ-2025B 玉米季 id=2：VN-YM-07(3)
    return [
        (1, "SQ-2025A", 1, "VN-RY-01", "水稻"),
        (1, "SQ-2025A", 2, "VN-RY-02", "水稻"),
        (2, "SQ-2025B", 3, "VN-YM-07", "玉米"),
    ]


@pytest.mark.parametrize("trait", list(TRAIT_CODES))
def test_trait_gap_matches_coverage_per_trait(shared, season_id, variety_id, variety_code, trait):
    g, cv, bk, _ = _entry(shared, season_id, variety_id, variety_code)
    in_gap = trait in g["missing_traits"]
    in_cov_missing = trait in cv["missing"]
    in_book_missing = trait in bk["missing_traits"]
    # 三个读口对同一性状的缺口判定必须完全一致，禁止单口红/其余绿
    assert in_gap == in_cov_missing == in_book_missing


@pytest.mark.parametrize("trait", list(TRAIT_CODES))
def test_covered_trait_consistency_per_trait(shared, season_id, variety_id, variety_code, trait):
    g, cv, bk, _ = _entry(shared, season_id, variety_id, variety_code)
    not_in_gap = trait not in g["missing_traits"]
    in_covered = trait in cv["covered"]
    if not_in_gap:
        assert in_covered
    # 田间本册读口必须带得出性状种类计数
    assert isinstance(bk["trait_kinds"], int) and bk["trait_kinds"] >= 0


def test_completeness_agreement(shared, season_id, variety_id, variety_code):
    g, cv, bk, checklist = _entry(shared, season_id, variety_id, variety_code)
    assert g["complete"] == cv["complete"]
    assert g["complete"] == (not bk["missing_traits"])
    pheno_step = next(s for s in checklist["steps"] if s["key"] == "pheno")
    assert pheno_step["ok"] == g["complete"]


def test_checklist_step_count_and_keys(shared, season_id, variety_id, variety_code):
    *_, checklist = _entry(shared, season_id, variety_id, variety_code)
    keys = [s["key"] for s in checklist["steps"]]
    assert keys == ["entry", "plots", "pheno", "dus", "formal"]
    assert all(("ok" in s and "label" in s) for s in checklist["steps"])


def test_gap_label_text(shared, season_id, variety_id, variety_code):
    g, _, _, _ = _entry(shared, season_id, variety_id, variety_code)
    if g["complete"]:
        assert g["gap_label"] == "核心性状齐套"
    else:
        assert g["gap_label"].startswith("缺 ")
        for code in g["missing_traits"]:
            assert code in g["gap_label"]


def test_required_traits_full_canonical_set(shared, season_id, variety_id, variety_code):
    g, cv, _, _ = _entry(shared, season_id, variety_id, variety_code)
    assert set(g["missing_traits"]).issubset(set(TRAIT_CODES))
    assert set(cv["missing"]).issubset(set(TRAIT_CODES))
    assert set(cv["covered"]).issubset(set(TRAIT_CODES))


# --- 维度 B：灯号与各季总览的全局口径 ---
def test_overview_lamp_shape(shared):
    chip = shared["client"].get(
        "/api/dashboard/overview", headers=shared["headers"]
    ).json()["paint_chip"]
    assert set(chip) >= {"slug", "aligned", "chip", "gaps", "formal", "dus", "pheno"}
    assert chip["slug"] == "st_paint_11"
    assert isinstance(chip["aligned"], bool)
    assert isinstance(chip["gaps"], list)


def test_overview_lamp_aligned_matches_gaps(shared):
    chip = shared["client"].get(
        "/api/dashboard/overview", headers=shared["headers"]
    ).json()["paint_chip"]
    assert chip["aligned"] == (len(chip["gaps"]) == 0)
    if chip["aligned"]:
        assert chip["chip"] == "口径已齐"
    else:
        assert chip["chip"] != "口径已齐"


@pytest.mark.parametrize("season_id", [1, 2])
def test_season_board_health_present(shared, season_id):
    board = shared["client"].get(
        f"/api/dashboard/season/{season_id}", headers=shared["headers"]
    ).json()
    assert "health" in board and "pipeline" in board
    assert board["health"]["grade"] in ("优", "中", "弱")
    assert set(board["pipeline"]["flags"]) == {
        "season_open",
        "plot_ok",
        "pheno_ok",
        "dus_sealed",
        "has_formal",
    }


@pytest.mark.parametrize("season_id", [1, 2])
def test_dus_progress_ratio_bounds(shared, season_id):
    prog = shared["client"].get(
        f"/api/reports/season/{season_id}/dus_progress", headers=shared["headers"]
    ).json()
    assert 0.0 <= prog["ready_ratio"] <= 1.0
    assert prog["candidates"] >= prog["sealed"]


@pytest.mark.parametrize("season_id", [1, 2])
def test_cert_ledger_dual_shadow_field(shared, season_id):
    ledger = shared["client"].get(
        f"/api/reports/season/{season_id}/cert_ledger", headers=shared["headers"]
    ).json()
    assert "dual_shadow_suspects" in ledger
    for item in ledger["items"]:
        assert set(item) >= {"variety_code", "formal_n", "draft_n", "voided_n"}


# --- 维度 C：写口门禁的契约常量（不实际封存，纯静态/读侧守卫） ---
def test_seal_mutex_prefix_constant():
    from season_rules import SEAL_MUTEX_PREFIX, seal_mutex_key

    assert SEAL_MUTEX_PREFIX == _MUTEX_PREFIX
    assert seal_mutex_key(7) == f"{_MUTEX_PREFIX}:7"


def test_coverage_gate_thresholds():
    from season_rules import (
        MIN_PHENO_ROWS_FOR_SEAL,
        MIN_REPLICATES,
        assert_coverage_ready_for_seal,
    )
    from fastapi import HTTPException

    assert MIN_PHENO_ROWS_FOR_SEAL == 5
    assert MIN_REPLICATES == 2
    incomplete = {
        "pheno_count": 9,
        "trait_kinds": 4,
        "replicate_groups": 2,
        "present_traits": ["T-PH"],
        "missing_traits": ["T-GL"],
        "complete": False,
    }
    with pytest.raises(HTTPException) as ei:
        assert_coverage_ready_for_seal(incomplete)
    assert ei.value.status_code == 409
    complete = {
        "pheno_count": 10,
        "trait_kinds": 5,
        "replicate_groups": 2,
        "present_traits": list(TRAIT_CODES),
        "missing_traits": [],
        "complete": True,
    }
    assert assert_coverage_ready_for_seal(complete) is None


@pytest.mark.parametrize("bad_count", [0, 1, 4])
def test_gate_rejects_low_pheno_rows(bad_count):
    from season_rules import assert_coverage_ready_for_seal
    from fastapi import HTTPException

    payload = {
        "pheno_count": bad_count,
        "trait_kinds": 5,
        "replicate_groups": 2,
        "present_traits": list(TRAIT_CODES),
        "missing_traits": [],
        "complete": True,
    }
    with pytest.raises(HTTPException):
        assert_coverage_ready_for_seal(payload)


@pytest.mark.parametrize("bad_reps", [0, 1])
def test_gate_rejects_low_replicates(bad_reps):
    from season_rules import assert_coverage_ready_for_seal
    from fastapi import HTTPException

    payload = {
        "pheno_count": 6,
        "trait_kinds": 5,
        "replicate_groups": bad_reps,
        "present_traits": list(TRAIT_CODES),
        "missing_traits": [],
        "complete": True,
    }
    with pytest.raises(HTTPException):
        assert_coverage_ready_for_seal(payload)


# --- 维度 D：核心性状字典与逐性状合理区间（参数化 5 性状 × 多断言） ---
@pytest.mark.parametrize("trait", list(TRAIT_CODES))
def test_trait_defs_exposed(shared, trait):
    codes = [t["code"] for t in shared["client"].get("/api/traits", headers=shared["headers"]).json()["items"]]
    assert trait in codes
    assert len(codes) == len(TRAIT_CODES)


@pytest.mark.parametrize("trait", list(TRAIT_CODES))
def test_phenotype_plausible_accepts_midrange(shared, trait):
    from models import phenotype_plausible

    mid = {
        "T-PH": 120.0,
        "T-HD": 100.0,
        "T-YL": 500.0,
        "T-RS": 5.0,
        "T-GL": 3.0,
    }[trait]
    assert phenotype_plausible(trait, mid) is True


@pytest.mark.parametrize("trait", list(TRAIT_CODES))
def test_phenotype_plausible_rejects_out_of_range(shared, trait):
    from models import phenotype_plausible

    assert phenotype_plausible(trait, -999.0) is False
    assert phenotype_plausible(trait, 999999.0) is False


@pytest.mark.parametrize("trait", list(TRAIT_CODES))
def test_check_phenotype_coverage_missing_set(shared, trait):
    from policies import check_phenotype_coverage

    missing = check_phenotype_coverage(set(TRAIT_CODES) - {trait})
    assert trait in missing
    assert check_phenotype_coverage(set(TRAIT_CODES)) == []


# --- 维度 E：逐季读口结构契约（2 季 × 多端点） ---
@pytest.mark.parametrize("season_id", [1, 2])
def test_coverage_required_traits_canonical(shared, season_id):
    cov = shared["client"].get(
        f"/api/reports/season/{season_id}/coverage", headers=shared["headers"]
    ).json()
    assert cov["required_traits"] == list(TRAIT_CODES)
    for row in cov["rows"]:
        assert set(row) >= {"variety_code", "covered", "missing", "complete"}
        assert row["complete"] == (len(row["missing"]) == 0)


@pytest.mark.parametrize("season_id", [1, 2])
def test_trait_gaps_core_traits_canonical(shared, season_id):
    gaps = shared["client"].get(
        f"/api/reports/season/{season_id}/trait_gaps", headers=shared["headers"]
    ).json()
    assert gaps["core_traits"] == list(TRAIT_CODES)
    assert gaps["incomplete_count"] == sum(1 for x in gaps["items"] if not x["complete"])


@pytest.mark.parametrize("season_id", [1, 2])
def test_fieldbook_summary_shape(shared, season_id):
    book = shared["client"].get(
        f"/api/fieldbook/season/{season_id}", headers=shared["headers"]
    ).json()
    summary = book["summary"]
    assert set(summary) >= {
        "varieties",
        "dus_sealed",
        "formal_certs",
        "draft_certs",
        "required_traits",
    }
    assert summary["required_traits"] == list(TRAIT_CODES)
    for row in book["rows"]:
        assert set(row) >= {"variety_id", "replicate_ok", "missing_traits", "dus", "certs"}


@pytest.mark.parametrize("season_id", [1, 2])
def test_ready_queue_only_sealed_without_formal(shared, season_id):
    q = shared["client"].get(
        f"/api/fieldbook/ready_queue?season_id={season_id}", headers=shared["headers"]
    ).json()
    for item in q["items"]:
        assert item["missing_traits"] is not None
        assert item["season_id"] == season_id


# --- 维度 F：锁与审计读口、空桩、鉴权的逐端点契约 ---
def test_locks_listing_shape(shared):
    items = shared["client"].get("/api/locks", headers=shared["headers"]).json()["items"]
    for lk in items:
        assert set(lk) == {"lock_key", "holder", "acquired_at", "ttl_seconds"}


def test_audit_logs_shape(shared):
    items = shared["client"].get("/api/audit/logs?limit=50", headers=shared["headers"]).json()["items"]
    for a in items:
        assert set(a) >= {"id", "actor", "action", "target", "created_at"}


def test_audit_history_shape(shared):
    items = shared["client"].get("/api/audit/history?limit=50", headers=shared["headers"]).json()["items"]
    for h in items:
        assert set(h) >= {"table_name", "row_id", "field", "actor", "created_at"}


@pytest.mark.parametrize("path,expected", [
    ("/api/stubs/molecular_lab/", None),
    ("/api/stubs/weather_station/", None),
])
def test_stub_info_shape(shared, path, expected):
    body = shared["client"].get(path, headers=shared["headers"]).json()
    assert body["status"] == "not_implemented"
    assert "hint" in body


def test_health_contract(shared):
    body = shared["client"].get("/api/health").json()
    assert body["ok"] is True
    assert body["service"] == "seedtrial"


def test_me_identity(shared):
    me = shared["client"].get("/api/auth/me", headers=shared["headers"]).json()
    assert me["username"] == "dispatcher"
    assert me["role"] == "dispatcher"


@pytest.mark.parametrize("pillar,threshold", [
    ("specificity", 0.75),
    ("uniformity", 0.80),
    ("stability", 0.70),
])
def test_score_ok_thresholds(shared, pillar, threshold):
    from models import score_ok

    assert score_ok(pillar, threshold) is True
    assert score_ok(pillar, threshold - 0.01) is False


@pytest.mark.parametrize("season_id", [1, 2])
def test_season_listing_shape(shared, season_id):
    items = shared["client"].get("/api/trials/seasons", headers=shared["headers"]).json()["items"]
    s = next(x for x in items if x["id"] == season_id)
    assert set(s) >= {"id", "code", "crop", "region", "year", "status", "label"}
