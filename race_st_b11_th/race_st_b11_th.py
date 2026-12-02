#!/usr/bin/env python3 -I
"""并发双请求脚本 race_st_b11_th（seedtrial-bugfix-11）。

两路会话同时对同一 DUS 抢占位键「覆盖封存互斥」发起封存：

  场景一（覆盖齐套）：必须一成一败。胜者落正式封存戳，败者只留「覆盖封存争用」
      审计痕，row_locks 正式栏只许一行，绝无两个封存戳。
  场景二（覆盖不足）：两路都必须被覆盖门挡下（409），互斥键一个都不许落，
      dus_reviews 无封存戳。

脚本默认用 FastAPI TestClient 在进程内起真实 ASGI 应用 + 双线程并发，
不依赖外部端口；也可用 --url 指向已运行的 uvicorn 走真实 HTTP。

用法：
  python -I race_st_b11_th/race_st_b11_th.py
  python -I race_st_b11_th/race_st_b11_th.py --url http://127.0.0.1:12720
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(ROOT / "tests"))

MUTEX_PREFIX = "覆盖封存互斥"
PASS_PILLARS = {"specificity": 0.9, "uniformity": 0.88, "stability": 0.82}
LEGAL = {"T-PH": 120.0, "T-HD": 95.0, "T-YL": 520.0, "T-RS": 3.0, "T-GL": 2.0}


def _seed_db(db_path: Path) -> None:
    os.environ["SEEDTRIAL_DB"] = str(db_path)
    os.environ["SEEDTRIAL_STATIC"] = str(ROOT / "frontend")
    import db as dbmod

    dbmod.DB_PATH = db_path
    dbmod.init_db(force=True)


def _maize_ids(client, headers):
    seasons = client.get("/api/trials/seasons", headers=headers).json()["items"]
    sid = next(s["id"] for s in seasons if s["code"] == "SQ-2025B")
    varieties = client.get("/api/trials/varieties", headers=headers).json()["items"]
    vid = next(v["id"] for v in varieties if v["code"] == "VN-YM-07")
    code = "VN-YM-07"
    plots = client.get(f"/api/plots?season_id={sid}", headers=headers).json()["items"]
    pids = [p["id"] for p in plots if p["variety_code"] == code and p["plot_role"] == "candidate"]
    return sid, vid, pids


def _login(client):
    r = client.post(
        "/api/auth/login", json={"username": "dispatcher", "password": "seedtrial"}
    )
    r.raise_for_status()
    return {"Authorization": "Bearer " + r.json()["token"]}


def _record(client, headers, pids, traits):
    for pid in pids:
        for code in traits:
            r = client.post(
                "/api/phenotypes",
                headers=headers,
                json={"plot_id": pid, "trait_code": code, "value_num": LEGAL[code]},
            )
            r.raise_for_status()


def _review(client, headers, sid, vid):
    r = client.post(
        "/api/dus/reviews",
        headers=headers,
        json={"season_id": sid, "variety_id": vid, **PASS_PILLARS},
    )
    r.raise_for_status()
    return r.json()["id"]


def _concurrent(app, dus_id):
    results = []
    errors = []
    barrier = threading.Barrier(2)

    def worker():
        try:
            from fastapi.testclient import TestClient

            with TestClient(app) as c:
                headers = _login(c)
                barrier.wait()
                r = c.post(f"/api/dus/{dus_id}/seal", headers=headers)
                results.append(r.status_code)
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return sorted(results), errors


def run_inprocess() -> dict:
    from fastapi.testclient import TestClient

    tmp = Path(tempfile.mkdtemp(prefix="race_b11_")) / "race.db"
    _seed_db(tmp)
    import app as appmod

    report = {"full": {}, "thin": {}}
    with TestClient(appmod.app) as client:
        headers = _login(client)
        sid, vid, pids = _maize_ids(client, headers)

        # 场景一：覆盖齐套
        from models import TRAIT_CODES

        _record(client, headers, pids, list(TRAIT_CODES))
        dus_full = _review(client, headers, sid, vid)
        statuses, errors = _concurrent(appmod.app, dus_full)
        logs = client.get("/api/audit/logs?limit=300", headers=headers).json()["items"]
        locks = client.get("/api/locks", headers=headers).json()["items"]
        sealed = [
            d
            for d in client.get("/api/dus", headers=headers).json()["items"]
            if d["id"] == dus_full and d["status"] == "sealed"
        ]
        report["full"] = {
            "statuses": statuses,
            "errors": errors,
            "sealed_rows": len(sealed),
            "contention_traces": len([a for a in logs if a["action"] == "覆盖封存争用"]),
            "seal_audit_rows": len([a for a in logs if a["action"] == "封存DUS"]),
            "mutex_lock_rows": len(
                [lk for lk in locks if lk["lock_key"] == f"{MUTEX_PREFIX}:{dus_full}"]
            ),
        }

        # 场景二：覆盖不足（新季用同一玉米库的另一个品种：对照玉米 VN-CK-Y 无记载）
        vars2 = client.get("/api/trials/varieties", headers=headers).json()["items"]
        ck = next(v for v in vars2 if v["code"] == "VN-CK-Y")
        ck_plots = client.get(f"/api/plots?season_id={sid}", headers=headers).json()["items"]
        ck_pids = [p["id"] for p in ck_plots if p["variety_code"] == "VN-CK-Y"]
        _record(client, headers, ck_pids, ["T-PH"])
        dus_thin = _review(client, headers, sid, ck["id"])
        thin_statuses, thin_errors = _concurrent(appmod.app, dus_thin)
        thin_locks = client.get("/api/locks", headers=headers).json()["items"]
        thin_sealed = [
            d
            for d in client.get("/api/dus", headers=headers).json()["items"]
            if d["id"] == dus_thin and d["status"] == "sealed"
        ]
        report["thin"] = {
            "statuses": thin_statuses,
            "errors": thin_errors,
            "sealed_rows": len(thin_sealed),
            # 只核对薄覆盖这个 dus 自己的互斥键；覆盖不足必须一个都不许落
            "mutex_lock_rows": len(
                [
                    lk
                    for lk in thin_locks
                    if lk["lock_key"] == f"{MUTEX_PREFIX}:{dus_thin}"
                ]
            ),
        }
    return report


def run_http(base_url: str) -> dict:
    import httpx

    report = {}
    with httpx.Client(base_url=base_url, timeout=30.0) as client:
        r = client.post(
            "/api/auth/login", json={"username": "dispatcher", "password": "seedtrial"}
        )
        r.raise_for_status()
        headers = {"Authorization": "Bearer " + r.json()["token"]}
        sid, vid, pids = _maize_ids(client, headers)
        from models import TRAIT_CODES

        _record(client, headers, pids, list(TRAIT_CODES))
        dus_id = _review(client, headers, sid, vid)
        barrier = threading.Barrier(2)
        out = []

        def worker():
            with httpx.Client(base_url=base_url, timeout=30.0) as c:
                h = _login(c)
                barrier.wait()
                out.append(c.post(f"/api/dus/{dus_id}/seal", headers=h).status_code)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        report["full"] = {"statuses": sorted(out)}
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="", help="可选：已运行服务的 base URL，走真实 HTTP")
    args = parser.parse_args()
    report = run_http(args.url) if args.url else run_inprocess()
    print(json.dumps(report, ensure_ascii=False, indent=2))

    ok = True
    if "full" in report:
        f = report["full"]
        if f.get("statuses") != [200, 409]:
            ok = False
        if f.get("sealed_rows") not in (None, 1):
            ok = False
        if f.get("mutex_lock_rows") not in (None, 1):
            ok = False
        if f.get("contention_traces") not in (None, 1):
            ok = False
    if "thin" in report:
        t = report["thin"]
        if t.get("statuses") != [409, 409]:
            ok = False
        if t.get("sealed_rows") != 0 or t.get("mutex_lock_rows") != 0:
            ok = False
    print("RACE_RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
