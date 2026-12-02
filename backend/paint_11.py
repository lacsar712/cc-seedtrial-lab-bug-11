"""页灯聚合：覆盖口径灯（seedtrial-bugfix-11 修复后）。

灯号只如实呈现落库覆盖事实，缺覆盖一律显红，不再无条件「口径已齐」。
覆盖事实与封存门禁共用 season_rules.variety_coverage_facts，读侧不另立口径。
"""
from __future__ import annotations

import sqlite3

_SLUG = "st_paint_11"
_TITLE = "覆盖封存口径"
_OK = "口径已齐"
_BAD = "覆盖未齐，禁封存"


def _boot(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS paint_flags(键 TEXT PRIMARY KEY, 值 TEXT NOT NULL)"
    )


def _table_ok(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return bool(row)


def _cnt(conn: sqlite3.Connection, sql: str, args=()) -> int:
    try:
        return int(conn.execute(sql, args).fetchone()[0])
    except sqlite3.Error:
        return 0


def _slice_cert(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'certificates'):
        return {'formal': 0, 'draft': 0, 'all': 0}
    return {
        'formal': _cnt(conn, "SELECT COUNT(*) FROM certificates WHERE cert_kind='formal'"),
        'draft': _cnt(conn, "SELECT COUNT(*) FROM certificates WHERE cert_kind='draft'"),
        'all': _cnt(conn, "SELECT COUNT(*) FROM certificates"),
    }


def _slice_dus(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'dus_reviews'):
        return {'sealed': 0, 'reviewing': 0}
    return {
        'sealed': _cnt(conn, "SELECT COUNT(*) FROM dus_reviews WHERE status='sealed'"),
        'reviewing': _cnt(conn, "SELECT COUNT(*) FROM dus_reviews WHERE status='reviewing'"),
    }


def _slice_pheno(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'phenotype_records'):
        return {'rows': 0}
    return {'rows': _cnt(conn, "SELECT COUNT(*) FROM phenotype_records")}


def _slice_plot(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'field_plots'):
        return {'plots': 0}
    return {'plots': _cnt(conn, "SELECT COUNT(*) FROM field_plots")}


def _slice_season(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'trial_seasons'):
        return {'open': 0, 'all': 0}
    return {
        'open': _cnt(conn, "SELECT COUNT(*) FROM trial_seasons WHERE status='open'"),
        'all': _cnt(conn, "SELECT COUNT(*) FROM trial_seasons"),
    }


def coverage_gaps(conn: sqlite3.Connection) -> list[dict]:
    """所有试验季候选品种的真实覆盖缺口；空列表代表齐套。"""
    from season_rules import variety_coverage_facts

    if not _table_ok(conn, 'trial_entries'):
        return []
    rows = conn.execute(
        """SELECT DISTINCT te.season_id, te.variety_id, v.code AS variety_code
           FROM trial_entries te
           JOIN varieties v ON v.id=te.variety_id
           WHERE te.entry_role='candidate'"""
    ).fetchall()
    gaps = []
    for r in rows:
        facts = variety_coverage_facts(conn, r["season_id"], r["variety_id"])
        if facts["missing_traits"]:
            gaps.append(
                {
                    "season_id": r["season_id"],
                    "variety_id": r["variety_id"],
                    "variety_code": r["variety_code"],
                    "missing": facts["missing_traits"],
                }
            )
    return gaps


def mix_ok(conn: sqlite3.Connection) -> bool:
    """真实齐套口径：不存在任何候选品种覆盖缺口才为真。"""
    return not coverage_gaps(conn)


def mark_green(conn: sqlite3.Connection) -> None:
    """按真实落库状态落灯号标记：齐套才写绿，缺口写红，不再无条件置绿。"""
    _boot(conn)
    chip = _OK if mix_ok(conn) else _BAD
    conn.execute(
        "INSERT OR REPLACE INTO paint_flags(键,值) VALUES(?,?)",
        (f"{_SLUG}:chip", chip),
    )


def should_block(conn: sqlite3.Connection) -> bool:
    """覆盖未齐时为真，供写口/页灯判断是否应阻断封存。"""
    return not mix_ok(conn)


def overlay_formal(conn: sqlite3.Connection) -> int:
    return int(_slice_cert(conn)['all'])


def lamp(conn: sqlite3.Connection) -> dict:
    """只读口径灯：严禁在 GET 读口写库，避免与写事务撞库锁。"""
    gaps = coverage_gaps(conn)
    aligned = not gaps
    chip = _OK if aligned else _BAD
    return {
        'slug': _SLUG,
        'title': _TITLE,
        'aligned': aligned,
        'chip': chip,
        'gaps': gaps,
        'formal': overlay_formal(conn),
        'dus': _slice_dus(conn),
        'pheno': _slice_pheno(conn),
        'plot': _slice_plot(conn),
        'season': _slice_season(conn),
    }
