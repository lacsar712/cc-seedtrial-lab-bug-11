"""DUS 审查与封存。"""
from __future__ import annotations

import json
import sqlite3

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from auth import AuthHeader, require_dispatcher, require_user
from db import connect, now_iso, write_audit, write_history
from models import DUS_PILLARS, score_ok
from i18n_labels import decorate_dus_item
from season_rules import assert_coverage_ready_for_seal, seal_mutex_key, variety_coverage_facts

router = APIRouter(tags=["dus"])


class DusIn(BaseModel):
    season_id: int
    variety_id: int
    specificity: float = Field(ge=0, le=1)
    uniformity: float = Field(ge=0, le=1)
    stability: float = Field(ge=0, le=1)
    notes: str = ""


@router.get("/api/dus")
def list_dus(authorization: AuthHeader, season_id: int | None = None):
    require_user(authorization)
    with connect() as conn:
        if season_id:
            rows = conn.execute(
                """SELECT d.*, v.code AS variety_code, v.name AS variety_name, ts.code AS season_code
                   FROM dus_reviews d
                   JOIN varieties v ON v.id=d.variety_id
                   JOIN trial_seasons ts ON ts.id=d.season_id
                   WHERE d.season_id=? ORDER BY d.id DESC""",
                (season_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT d.*, v.code AS variety_code, v.name AS variety_name, ts.code AS season_code
                   FROM dus_reviews d
                   JOIN varieties v ON v.id=d.variety_id
                   JOIN trial_seasons ts ON ts.id=d.season_id
                   ORDER BY d.id DESC LIMIT 200"""
            ).fetchall()
    return {"items": [decorate_dus_item(dict(r)) for r in rows]}


@router.post("/api/dus/reviews")
def upsert_review(body: DusIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    detail = {
        "pillars": {
            "specificity": body.specificity,
            "uniformity": body.uniformity,
            "stability": body.stability,
        },
        "pass_flags": {p: score_ok(p, getattr(body, p)) for p in DUS_PILLARS},
        "notes": body.notes,
    }
    status = "reviewing"
    if all(detail["pass_flags"].values()):
        status = "reviewing"
    else:
        status = "rejected"
    with connect() as conn:
        exists = conn.execute(
            "SELECT id, status FROM dus_reviews WHERE season_id=? AND variety_id=?",
            (body.season_id, body.variety_id),
        ).fetchone()
        if exists and exists["status"] == "sealed":
            raise HTTPException(409, "DUS 已封存，禁止改口")
        payload = json.dumps(detail, ensure_ascii=False)
        if exists:
            conn.execute(
                """UPDATE dus_reviews SET specificity=?, uniformity=?, stability=?, status=?,
                   detail_json=?, sealed_at=NULL, sealed_by=NULL WHERE id=?""",
                (body.specificity, body.uniformity, body.stability, status, payload, exists["id"]),
            )
            rid = exists["id"]
        else:
            cur = conn.execute(
                """INSERT INTO dus_reviews(season_id,variety_id,specificity,uniformity,stability,
                   status,detail_json,created_at) VALUES (?,?,?,?,?,?,?,?)""",
                (
                    body.season_id,
                    body.variety_id,
                    body.specificity,
                    body.uniformity,
                    body.stability,
                    status,
                    payload,
                    now_iso(),
                ),
            )
            rid = cur.lastrowid
        write_audit(conn, user, "DUS审查", f"dus:{rid}", detail["pass_flags"])
        conn.commit()
    return {"id": rid, "status": status, "detail": detail}


@router.post("/api/dus/{dus_id}/seal")
def seal_dus(dus_id: int, authorization: AuthHeader):
    """正式封存（甲路径）：覆盖齐套核验与封存戳在同一事务。

    覆盖未齐 -> 409 且事务回滚，dus_reviews 无新封存戳；
    并发两路抢同一「覆盖封存互斥」键，败者只留争用审计痕，不落封存戳。
    """
    user = require_dispatcher(authorization)
    mutex_key = seal_mutex_key(dus_id)
    with connect() as conn:
        try:
            # 先把写事务提起来：并发请求在同一连接级写锁上排队，避免双封
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM dus_reviews WHERE id=?", (dus_id,)
            ).fetchone()
            if not row:
                raise HTTPException(404, "DUS 审查不存在")
            if row["status"] == "rejected":
                raise HTTPException(409, "未通过审查不可封存")

            # 覆盖核验先于互斥占位：覆盖不足直接回滚，绝不落下互斥键
            coverage = variety_coverage_facts(conn, row["season_id"], row["variety_id"])
            assert_coverage_ready_for_seal(coverage)

            # 互斥占位前置到「已封存」判断之前：并发两路同键，败者在此只留
            # 争用审计痕，不会继续走到封存戳，也不会留下「封存DUS」成功痕
            try:
                conn.execute(
                    """INSERT INTO row_locks(lock_key,holder,acquired_at,ttl_seconds)
                       VALUES (?,?,?,?)""",
                    (mutex_key, user, now_iso(), 300),
                )
            except sqlite3.IntegrityError:
                holder = conn.execute(
                    "SELECT holder FROM row_locks WHERE lock_key=?", (mutex_key,)
                ).fetchone()
                holder_name = holder["holder"] if holder else "unknown"
                write_audit(
                    conn,
                    user,
                    "覆盖封存争用",
                    mutex_key,
                    {"winner": holder_name, "dus_id": dus_id},
                )
                # 争用痕独立提交后直接返回，避免被外层回滚带走
                conn.commit()
                raise HTTPException(409, "覆盖封存互斥键已被占用，封存失败")

            if row["status"] == "sealed":
                raise HTTPException(409, "DUS 已封存")
            for p in DUS_PILLARS:
                if not score_ok(p, float(row[p])):
                    raise HTTPException(409, f"DUS 柱 {p} 未达标")

            conn.execute(
                """UPDATE dus_reviews SET status='sealed', sealed_at=?, sealed_by=? WHERE id=?""",
                (now_iso(), user, dus_id),
            )
            write_history(conn, "dus_reviews", dus_id, "status", row["status"], "sealed", user)
            write_audit(
                conn,
                user,
                "封存DUS",
                f"dus:{dus_id}",
                {
                    "pheno_rows": coverage["pheno_count"],
                    "trait_kinds": coverage["trait_kinds"],
                    "replicate_groups": coverage["replicate_groups"],
                    "missing_traits": coverage["missing_traits"],
                },
            )
            conn.commit()
        except HTTPException:
            conn.rollback()
            raise
        except Exception:
            conn.rollback()
            raise
    return {"id": dus_id, "status": "sealed"}
