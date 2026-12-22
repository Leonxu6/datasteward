"""数据层：把留痕日志聚合成图表可用结构 + 实时探测平台健康/同步状态。

两类函数：
- 纯聚合（agg_audit / agg_sessions / agg_eval …）：只吃 list[dict]，无副作用、可单测。
- 实时探测（wh_* / flink_status / pg_slots / sr_pg_parity）：连 StarRocks / Flink REST / Postgres；
  全部 graceful——不可达只返回降级态、不抛异常；用 st.cache_data 短 TTL 去重，避免每次 rerun 重复打点。
"""
from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal

from dm.app.errors import safe_error_summary

_MAX_FLINK_JOBS = 1_000
_MAX_FLINK_JOB_ID = 128
_MAX_FLINK_RESPONSE_BYTES = 1 * 1024 * 1024
_FLINK_RESPONSE_CHUNK_BYTES = 64 * 1024
_MAX_PG_SLOTS = 1_000

try:  # 缓存装饰器：Streamlit 在则短 TTL 缓存，不在则 no-op（便于单测纯聚合）
    import streamlit as st

    def _cache(ttl=8):
        return st.cache_data(ttl=ttl, show_spinner=False)
except ModuleNotFoundError:  # pragma: no cover
    def _cache(ttl=8):
        def deco(fn):
            return fn
        return deco


def _ts(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", ""))
    except Exception:  # noqa: BLE001
        return None


def _step_sort_key(step: Mapping) -> tuple[int, int]:
    """Sort valid persisted step numbers first without trusting old log rows."""
    value = step.get("step_no")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return (1, 0)
    return (0, value)


def _log_text(value: object, *, fallback: str = "?") -> str:
    """Keep malformed JSON containers out of display labels and mapping keys."""
    return value if isinstance(value, str) and value else fallback


def _log_group_id(value: object) -> str | None:
    """Return a usable persisted group identifier without trusting arbitrary JSON."""
    return value if isinstance(value, str) and value else None


def _reject_json_constant(value: str):
    raise ValueError(f"non-standard JSON constant is not allowed: {value}")


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key is not allowed: {key}")
        result[key] = value
    return result


def _flink_json_object(response, *, endpoint: str) -> Mapping:
    """Return one successful Flink JSON object or fail the probe closed."""
    response.raise_for_status()
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_content(chunk_size=_FLINK_RESPONSE_CHUNK_BYTES):
        if not isinstance(chunk, (bytes, bytearray)):
            raise ValueError(f"Flink {endpoint} response yielded non-byte content")
        total += len(chunk)
        if total > _MAX_FLINK_RESPONSE_BYTES:
            raise ValueError(
                f"Flink {endpoint} response exceeds {_MAX_FLINK_RESPONSE_BYTES} bytes"
            )
        chunks.append(bytes(chunk))
    try:
        payload = json.loads(
            b"".join(chunks).decode("utf-8"),
            parse_constant=_reject_json_constant,
            object_pairs_hook=_unique_json_object,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"Flink {endpoint} response is not valid UTF-8 JSON") from exc
    if not isinstance(payload, Mapping):
        raise ValueError(f"Flink {endpoint} response must be a JSON object")
    return payload


def _fetch_flink_json(requests, url: str, *, endpoint: str) -> Mapping:
    response = requests.get(url, stream=True, timeout=5)
    try:
        return _flink_json_object(response, endpoint=endpoint)
    finally:
        response.close()


def _bounded_flink_jobs(payload: Mapping) -> list[Mapping]:
    jobs = payload.get("jobs", [])
    if not isinstance(jobs, list):
        raise ValueError("Flink jobs response must contain a jobs array")
    if len(jobs) > _MAX_FLINK_JOBS:
        raise ValueError(f"Flink jobs response exceeds {_MAX_FLINK_JOBS} entries")
    if not all(isinstance(job, Mapping) for job in jobs):
        raise ValueError("Flink jobs response contains a malformed job")
    seen_ids: set[str] = set()
    for job in jobs:
        job_id = job.get("jid")
        if (
            not isinstance(job_id, str)
            or not job_id
            or len(job_id) > _MAX_FLINK_JOB_ID
            or not job_id.isascii()
            or job_id != job_id.strip()
            or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in job_id)
        ):
            raise ValueError("Flink job id must be clean bounded ASCII text")
        identity = job_id.casefold()
        if identity in seen_ids:
            raise ValueError("Flink jobs response contains duplicate job ids")
        seen_ids.add(identity)
    return jobs


def _pg_slot_row(row: object) -> dict[str, object]:
    """Normalize one replication-slot row without coercing malformed health data."""
    if not isinstance(row, (list, tuple)) or len(row) != 3:
        raise ValueError("Postgres replication slot row is malformed")
    name, active, lag = row
    if not isinstance(name, str) or not name or name != name.strip():
        raise ValueError("Postgres replication slot name is malformed")
    if not isinstance(active, bool):
        raise ValueError("Postgres replication slot active state must be boolean")
    normalized_lag: int | None = None
    if lag is not None:
        if isinstance(lag, bool) or not isinstance(lag, (int, Decimal)):
            raise ValueError("Postgres replication slot lag must be a non-negative integer")
        try:
            normalized_lag = int(lag)
        except (OverflowError, ValueError) as exc:
            raise ValueError("Postgres replication slot lag must be a non-negative integer") from exc
        if normalized_lag < 0 or lag != normalized_lag:
            raise ValueError("Postgres replication slot lag must be a non-negative integer")
    return {"name": name, "active": active, "lag": normalized_lag}


# ============================ 纯聚合 ============================
def agg_audit(logs) -> dict:
    n = len(logs)
    ok = sum(1 for r in logs if r.get("ok") is True)
    durs = [
        duration
        for r in logs
        if (
            not isinstance((duration := r.get("duration_ms")), bool)
            and isinstance(duration, (int, float))
            and math.isfinite(duration)
            and duration >= 0
        )
    ]
    if durs:
        scale = max(durs)
        average_duration = (
            0
            if scale == 0
            else scale * (sum(value / scale for value in durs) / len(durs))
        )
    else:
        average_duration = None
    tools = Counter(_log_text(r.get("tool_name")) for r in logs)
    tables = Counter()
    for r in logs:
        tables_touched = r.get("tables_touched")
        if not isinstance(tables_touched, str):
            continue
        for t in tables_touched.split(","):
            t = t.strip()
            if t:
                tables[t] += 1
    return {
        "total": n, "ok": ok, "fail": n - ok,
        "success_rate": round(ok / n * 100) if n else None,
        "avg_ms": round(average_duration) if average_duration is not None else None,
        "by_tool": dict(tools),
        "by_table": tables.most_common(8),
        "durations": durs,
        "failures": [r for r in logs if r.get("ok") is not True][-20:][::-1],
        "recent": logs[-15:][::-1],
    }


def agg_sessions(steps) -> dict:
    grouped = {}
    for step in steps:
        sid = _log_group_id(step.get("session_id"))
        if sid is not None:
            grouped.setdefault(sid, []).append(step)
    order = list(grouped)
    channels, step_counts, recent, days = Counter(), [], [], Counter()
    for sid in order:
        ss = sorted(grouped[sid], key=_step_sort_key)
        head = ss[0] if ss else {}
        channels[head.get("channel") or "?"] += 1
        step_counts.append(len(ss))
        final = next((s["final_answer"] for s in reversed(ss) if s.get("final_answer")), "")
        recent.append({"sid": sid, "question": head.get("question", ""), "answer": final,
                       "channel": head.get("channel", ""), "ts": head.get("ts", ""), "steps": len(ss)})
        ts = _ts(head.get("ts"))
        if ts:
            days[ts.date().isoformat()] += 1
    trend = sorted(days.items())
    return {
        "n_sessions": len(order), "n_questions": len(order),
        "avg_steps": round(sum(step_counts) / len(step_counts), 1) if step_counts else None,
        "by_channel": dict(channels),
        "recent": recent[::-1], "order": order,
        "trend_x": [d for d, _ in trend], "trend_y": [c for _, c in trend],
    }


def session_steps(sid, steps):
    return sorted((s for s in steps if s.get("session_id") == sid), key=_step_sort_key)


def parse_tool_call(content):
    """Parse one persisted tool-call display record without trusting ambiguous JSON."""
    s = str(content)
    name, _, rest = s.partition("  ")
    short = name.split("__")[-1].strip()
    try:
        args = json.loads(
            rest,
            parse_constant=_reject_json_constant,
            object_pairs_hook=_unique_json_object,
        )
    except (json.JSONDecodeError, ValueError, TypeError):
        args = {}
    if not isinstance(args, dict):
        args = {}
    return short, args


def agg_eval(runs) -> dict:
    by = {}
    for row in runs:
        run_id = _log_group_id(row.get("run_id"))
        if run_id is not None:
            by.setdefault(run_id, []).append(row)
    order = list(by)
    trend = []
    for rid in order:
        rr = by[rid]
        total = len(rr)
        passed = sum(1 for r in rr if r.get("passed") is True)
        trend.append({"run_id": rid, "total": total, "passed": passed,
                      "rate": round(passed / total * 100) if total else 0,
                      "ts": rr[0].get("ts") if rr else ""})
    latest_rows = by[order[-1]] if order else []
    cats = {}
    for r in latest_rows:
        c = _log_text(r.get("category"))
        cats.setdefault(c, [0, 0])
        cats[c][1] += 1
        if r.get("passed") is True:
            cats[c][0] += 1
    by_cat = [{"cat": c, "passed": v[0], "total": v[1], "rate": round(v[0] / v[1] * 100) if v[1] else 0}
              for c, v in cats.items()]
    return {"trend": trend, "latest": trend[-1] if trend else None,
            "latest_rows": latest_rows, "by_cat": by_cat, "order": order, "by_run": by}


# ============================ 实时探测（graceful）============================
@_cache(ttl=6)
def wh_health() -> dict:
    import time as _t
    from dm.config import WH_DB, WH_HOST, WH_PORT
    from dm.warehouse.store import connect_ro
    info = {"host": WH_HOST, "port": WH_PORT, "db": WH_DB, "ok": False, "latency_ms": None, "error": ""}
    try:
        t0 = _t.perf_counter()
        con = connect_ro()
        try:
            con.execute("SELECT 1").fetchone()
        finally:
            con.close()
        info["ok"] = True
        info["latency_ms"] = round((_t.perf_counter() - t0) * 1000)
    except Exception as exc:  # noqa: BLE001
        info["error"] = safe_error_summary("StarRocks 健康检查", exc)
    return info


@_cache(ttl=10)
def wh_table_stats() -> dict:
    from dm.schema import TABLES
    from dm.warehouse.store import connect_ro
    out = {"rows": [], "total": 0, "n_tables": len(TABLES), "n_nonempty": 0,
           "freshness": None, "ok": False, "error": ""}
    try:
        con = connect_ro()
        try:
            for t in TABLES:
                try:
                    n = con.execute(f'SELECT COUNT(*) FROM `{t["name"]}`').fetchone()[0]
                except Exception:  # noqa: BLE001
                    n = None
                out["rows"].append({"table": t["name"], "cn": t["cn"], "rows": n})
                if n:
                    out["total"] += n
                    out["n_nonempty"] += 1
            try:
                f = con.execute("SELECT MAX(update_time) FROM inventory").fetchone()[0]
                out["freshness"] = str(f) if f else None
            except Exception:  # noqa: BLE001
                pass
            out["ok"] = bool(out["rows"]) and all(
                row["rows"] is not None for row in out["rows"]
            )
        finally:
            con.close()
    except Exception as exc:  # noqa: BLE001
        out["error"] = safe_error_summary("StarRocks 表统计", exc)
    return out


@_cache(ttl=6)
def flink_status() -> dict:
    import requests
    from dm.config import FLINK_URL
    out = {"ok": False, "url": FLINK_URL, "version": None, "taskmanagers": None,
           "slots_total": None, "slots_available": None, "jobs_running": None,
           "jobs_failed": None, "jobs": [], "cdc": None, "error": ""}
    try:
        ov = _fetch_flink_json(
            requests,
            f"{FLINK_URL}/overview",
            endpoint="overview",
        )
        out.update(version=ov.get("flink-version"), taskmanagers=ov.get("taskmanagers"),
                   slots_total=ov.get("slots-total"), slots_available=ov.get("slots-available"),
                   jobs_running=ov.get("jobs-running"), jobs_failed=ov.get("jobs-failed"))
        jo = _fetch_flink_json(
            requests,
            f"{FLINK_URL}/jobs/overview",
            endpoint="jobs overview",
        )
        jobs = []
        for j in _bounded_flink_jobs(jo):
            tk = j.get("tasks", {})
            if not isinstance(tk, Mapping):
                raise ValueError("Flink job tasks must be a JSON object")
            jobs.append({
                "jid": j.get("jid"), "name": j.get("name"), "state": j.get("state"),
                "duration_ms": j.get("duration"), "start": j.get("start-time"),
                "t_running": tk.get("running"), "t_total": tk.get("total"), "t_failed": tk.get("failed")})
        out["jobs"] = jobs
        running = [j for j in out["jobs"] if j["state"] == "RUNNING"]
        out["cdc"] = running[0] if running else (out["jobs"][0] if out["jobs"] else None)
        out["ok"] = True
    except Exception as exc:  # noqa: BLE001
        out["error"] = safe_error_summary("Flink 状态探测", exc)
    return out


@_cache(ttl=8)
def pg_slots() -> dict:
    out = {"ok": False, "available": True, "slots": [], "n_active": 0, "max_lag": None, "error": ""}
    try:
        import psycopg
    except ModuleNotFoundError:
        out["available"] = False
        out["error"] = "psycopg 未安装（pip install -e .[dev] 后可用）"
        return out
    from dm.config import PG_DB, PG_HOST, PG_PASSWORD, PG_PORT, PG_USER
    try:
        with psycopg.connect(host=PG_HOST, port=PG_PORT, user=PG_USER, password=PG_PASSWORD,
                             dbname=PG_DB, connect_timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT slot_name, active, "
                    "pg_wal_lsn_diff(pg_current_wal_lsn(), confirmed_flush_lsn) AS lag "
                    "FROM pg_replication_slots ORDER BY slot_name;")
                rows = list(cur.fetchmany(_MAX_PG_SLOTS + 1))
                if len(rows) > _MAX_PG_SLOTS:
                    raise ValueError(
                        f"Postgres replication slot catalog exceeds {_MAX_PG_SLOTS} entries"
                    )
                slots = [_pg_slot_row(row) for row in rows]
                out["slots"] = slots
        out["n_active"] = sum(1 for s in out["slots"] if s["active"])
        lags = [s["lag"] for s in out["slots"] if s["lag"] is not None]
        out["max_lag"] = max(lags) if lags else None
        out["ok"] = True
    except Exception as exc:  # noqa: BLE001
        out["error"] = safe_error_summary("Postgres replication slot 探测", exc)
    return out


@_cache(ttl=15)
def sr_pg_parity() -> dict:
    from dm.schema import TABLES
    out = {"ok": False, "rows": [], "n_match": 0, "pg_ok": False, "error": ""}
    sr = {}
    try:
        from dm.warehouse.store import connect_ro
        con = connect_ro()
        try:
            for t in TABLES:
                try:
                    sr[t["name"]] = con.execute(f'SELECT COUNT(*) FROM `{t["name"]}`').fetchone()[0]
                except Exception:  # noqa: BLE001
                    sr[t["name"]] = None
        finally:
            con.close()
    except Exception as exc:  # noqa: BLE001
        out["error"] = safe_error_summary("StarRocks 对账", exc)
    pg = {}
    try:
        import psycopg
        from dm.config import PG_DB, PG_HOST, PG_PASSWORD, PG_PORT, PG_USER
        with psycopg.connect(host=PG_HOST, port=PG_PORT, user=PG_USER, password=PG_PASSWORD,
                             dbname=PG_DB, connect_timeout=3) as conn:
            for t in TABLES:
                try:
                    with conn.cursor() as cur:
                        cur.execute(f'SELECT COUNT(*) FROM public."{t["name"]}"')
                        pg[t["name"]] = cur.fetchone()[0]
                except Exception:  # noqa: BLE001
                    conn.rollback()
                    pg[t["name"]] = None
        out["pg_ok"] = bool(pg) and all(value is not None for value in pg.values())
    except ModuleNotFoundError:
        out["error"] = (out["error"] + " psycopg 未安装").strip()
    except Exception as exc:  # noqa: BLE001
        pg_error = safe_error_summary("Postgres 对账", exc)
        out["error"] = " · ".join(part for part in (out["error"], pg_error) if part)
    for t in TABLES:
        s, p = sr.get(t["name"]), pg.get(t["name"])
        match = s is not None and p is not None and s == p
        out["rows"].append({"table": t["name"], "cn": t["cn"], "pg": p, "sr": s, "match": match})
        if match:
            out["n_match"] += 1
    out["ok"] = bool(sr) and all(value is not None for value in sr.values())
    return out


def fmt_bytes(n):
    if n is None:
        return "—"
    if n < 1024:
        return f"{n} B"
    if n < 1024 ** 2:
        return f"{n / 1024:.1f} KB"
    return f"{n / 1024 ** 2:.1f} MB"


def fmt_duration(ms):
    if not ms:
        return "—"
    s = ms / 1000
    if s < 60:
        return f"{s:.0f}s"
    if s < 3600:
        return f"{s / 60:.0f}m"
    return f"{s / 3600:.1f}h"
