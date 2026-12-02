"""埋雷三：覆盖封存互斥（并发修段，占位键「覆盖封存互斥」）。

两路同时抢同一品种的封存互斥键：只许一路盖正式封存戳，败阵会话只留
「覆盖争用痕」（审计），row_locks 正式栏不得被败阵占红。
修复前 seal_dus 没有任何互斥，两个并发请求会双双封存成功，本组应见红。
"""
from __future__ import annotations

import threading

from fastapi.testclient import TestClient

from b11_helpers import (
    candidate_plots,
    get_maize,
    make_review,
    record_full_coverage,
)

MUTEX_PREFIX = "覆盖封存互斥"


def _login(client: TestClient) -> dict:
    r = client.post(
        "/api/auth/login", json={"username": "dispatcher", "password": "seedtrial"}
    )
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _concurrent_seal(app, dus_id: int) -> tuple[list, list, Exception | None]:
    results: list = []
    errors: list = []
    barrier = threading.Barrier(2)

    def worker():
        try:
            with TestClient(app) as c:
                headers = _login(c)
                barrier.wait()
                results.append(c.post(f"/api/dus/{dus_id}/seal", headers=headers).status_code)
        except Exception as exc:  # noqa: BLE001 - 并发下任何异常都要带回主线程
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return sorted(results), errors, (errors[0] if errors else None)


def test_concurrent_seal_only_one_wins(client, auth):
    season_id, variety_id = get_maize(client, auth)
    plots = candidate_plots(client, auth, season_id, variety_id)
    record_full_coverage(client, auth, plots)
    dus_id = make_review(client, auth, season_id, variety_id)

    statuses, errors, boom = _concurrent_seal(client.app, dus_id)

    assert boom is None
    # 一成一败：不允许两个 200，也不允许两个都失败
    assert statuses == [200, 409]

    sealed = [
        d
        for d in client.get("/api/dus", headers=auth).json()["items"]
        if d["id"] == dus_id and d["status"] == "sealed"
    ]
    assert len(sealed) == 1


def test_loser_leaves_contention_trace_only(client, auth):
    season_id, variety_id = get_maize(client, auth)
    plots = candidate_plots(client, auth, season_id, variety_id)
    record_full_coverage(client, auth, plots)
    dus_id = make_review(client, auth, season_id, variety_id)

    statuses, _, boom = _concurrent_seal(client.app, dus_id)
    assert boom is None and statuses == [200, 409]

    logs = client.get("/api/audit/logs?limit=300", headers=auth).json()["items"]
    # 败阵会话只留争用痕，不得留「封存DUS」成功痕（成功封存恰好只有一次）
    seal_oks = [a for a in logs if a["action"] == "封存DUS"]
    assert len(seal_oks) == 1
    contention = [a for a in logs if a["action"] == "覆盖封存争用"]
    assert len(contention) == 1
    detail = contention[0]
    assert detail["target"] == f"{MUTEX_PREFIX}:{dus_id}"


def test_mutex_key_occupies_formal_lock_row_once(client, auth):
    season_id, variety_id = get_maize(client, auth)
    plots = candidate_plots(client, auth, season_id, variety_id)
    record_full_coverage(client, auth, plots)
    dus_id = make_review(client, auth, season_id, variety_id)

    statuses, _, boom = _concurrent_seal(client.app, dus_id)
    assert boom is None and statuses == [200, 409]

    locks = client.get("/api/locks", headers=auth).json()["items"]
    mutex_rows = [lk for lk in locks if lk["lock_key"] == f"{MUTEX_PREFIX}:{dus_id}"]
    # 正式栏只许一行、一个持有人；败阵者不得在锁表另占一行
    assert len(mutex_rows) == 1
    assert mutex_rows[0]["holder"] == "dispatcher"


def test_thin_coverage_never_reaches_mutex(client, auth):
    season_id, variety_id = get_maize(client, auth)
    plots = candidate_plots(client, auth, season_id, variety_id)
    # 覆盖不足：并发两路都必须被覆盖门挡住，互斥键一个都不许落
    from b11_helpers import record_traits

    record_traits(client, auth, plots, ["T-PH"])
    dus_id = make_review(client, auth, season_id, variety_id)

    statuses, _, boom = _concurrent_seal(client.app, dus_id)
    assert boom is None
    assert statuses == [409, 409]

    locks = client.get("/api/locks", headers=auth).json()["items"]
    assert not [lk for lk in locks if lk["lock_key"].startswith(MUTEX_PREFIX)]
    sealed = [
        d
        for d in client.get("/api/dus", headers=auth).json()["items"]
        if d["id"] == dus_id and d["status"] == "sealed"
    ]
    assert sealed == []
