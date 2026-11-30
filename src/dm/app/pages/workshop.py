"""🛠️ Workshop 操作应用（任务队列）——对标 Palantir 的操作型应用(Inbox 模式)。

把数据变成一线可执行的动作：缺料预警 → 一键生成采购申请；可发货订单 → 一键发起发货。
按钮触发**治理化 Action**（默认进待审批，受权限约束、可回滚），而非纯看板——这是 Palantir
"操作型应用 vs 纯仪表盘"的分界：能否经 Action 改变现实。
"""
from __future__ import annotations

import pandas as pd
import streamlit as st

from .. import components as C
from ..errors import safe_error_summary
from dm.ontology import execute_action
from dm.security import ROLES, User
from dm.warehouse.store import connect_ro

_QUEUE_PAGE_SIZE = 15
_MAX_QUEUE_QUERY_ROWS = 100

_DELIVERY_QUEUE_SQL = (
    "SELECT so.so_id, so.material_id, "
    "SUM(so.qty)-COALESCE(MAX(d.allocated),0) AS qty, "
    "COALESCE(MAX(inv.stock),0) AS stock "
    "FROM sales_order so LEFT JOIN "
    "(SELECT material_id, SUM(qty) stock FROM inventory GROUP BY material_id) inv "
    "ON inv.material_id=so.material_id LEFT JOIN "
    "(SELECT so_id, material_id, SUM(qty) allocated FROM delivery_note "
    "GROUP BY so_id, material_id) d "
    "ON d.so_id=so.so_id AND d.material_id=so.material_id "
    "WHERE so.status='未完成' GROUP BY so.so_id, so.material_id "
    "HAVING SUM(so.qty)>COALESCE(MAX(d.allocated),0) "
    "ORDER BY so.so_id, so.material_id"
)


def _queue_records(description: object, rows: object) -> list[dict]:
    """Convert a driver batch without silently truncating malformed queue rows."""
    if isinstance(description, (str, bytes, bytearray, dict)):
        raise ValueError("queue query returned malformed column metadata")
    try:
        descriptors = list(description)
    except TypeError as exc:
        raise ValueError("queue query returned malformed column metadata") from exc
    columns: list[str] = []
    for item in descriptors:
        if isinstance(item, (str, bytes, bytearray, dict)):
            raise ValueError("queue query returned malformed column metadata")
        try:
            columns.append(item[0])
        except (TypeError, IndexError) as exc:
            raise ValueError("queue query returned malformed column metadata") from exc
    if any(not isinstance(column, str) or not column for column in columns):
        raise ValueError("queue query returned invalid column names")
    if len(columns) != len(set(columns)):
        raise ValueError("queue query returned duplicate column names")
    if not isinstance(rows, (list, tuple)):
        raise ValueError("queue query returned an invalid row batch")

    records: list[dict] = []
    for row in rows:
        if isinstance(row, (str, bytes, bytearray, dict)):
            raise ValueError("queue rows must be non-text positional sequences")
        try:
            width = len(row)
        except TypeError as exc:
            raise ValueError("queue rows must be sized sequences") from exc
        if width != len(columns):
            raise ValueError("queue row width does not match result columns")
        records.append(dict(zip(columns, row)))
    return records


def _q(sql: str, *, limit: int = _QUEUE_PAGE_SIZE) -> tuple[list[dict], bool]:
    """Read one bounded queue page and report whether more rows exist."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _MAX_QUEUE_QUERY_ROWS:
        raise ValueError(f"queue limit must be an integer between 1 and {_MAX_QUEUE_QUERY_ROWS}")
    con = connect_ro()
    try:
        cur = con.execute(sql)
        rows = cur.fetchmany(limit + 1)
        return _queue_records(cur.description, rows[:limit]), len(rows) > limit
    finally:
        con.close()


def render():
    role = st.selectbox("以角色操作（决定可执行哪些 Action）", ROLES, index=ROLES.index("管理员"))
    u = User("Workshop用户", role, "补货/发货操作")
    C.html('<div class="dm-muted">操作型应用：下面是"待处理任务队列"，点按钮发起治理化 Action（进待审批→审批台批准写回）。</div>')
    t0, t1 = st.tabs(["🔴 缺料预警 → 采购申请", "📦 可发货订单 → 发起发货"])

    with t0:
        try:
            rows, truncated = _q(
                "SELECT m.material_id, m.name, m.safety_stock, "
                "COALESCE(SUM(i.qty),0) AS stock "
                "FROM material m LEFT JOIN inventory i ON i.material_id=m.material_id "
                "GROUP BY m.material_id, m.name, m.safety_stock "
                "HAVING COALESCE(SUM(i.qty),0) < m.safety_stock ORDER BY m.material_id")
        except Exception as exc:  # noqa: BLE001
            C.banner(safe_error_summary("读取缺料任务", exc) + "（确认隧道转发 9030）")
            return
        C.kpi_row([("本页缺料物料", len(rows), "库存<安全库存", "warn" if rows else "ok")], min_w=160)
        if truncated:
            st.caption(f"结果超过 {_QUEUE_PAGE_SIZE} 条；本页仅显示最靠前的任务，请处理后刷新。")
        if not rows:
            st.success("无缺料物料。")
        for r in rows:
            gap = r["safety_stock"] - r["stock"]
            with C.card(f'{r["material_id"]} · {r["name"]}（库存 {r["stock"]} < 安全 {r["safety_stock"]}，缺口 {gap}）'):
                c1, c2, c3 = st.columns([2, 2, 2])
                sup = c1.text_input("供应商", "S001", key=f"sup_{r['material_id']}")
                q = c2.number_input("申请数量", min_value=1, value=int(max(gap, 1)), key=f"q_{r['material_id']}")
                if c3.button("生成采购申请", key=f"pr_{r['material_id']}"):
                    try:
                        res = execute_action(
                            "create_purchase_requisition",
                            {"material_id": r["material_id"], "supplier_id": sup, "qty": int(q)},
                            user=u,
                            approve=False,
                        )
                    except Exception as exc:  # noqa: BLE001
                        C.banner(safe_error_summary("生成采购申请", exc))
                    else:
                        _show(res)

    with t1:
        try:
            rows, truncated = _q(_DELIVERY_QUEUE_SQL)
        except Exception as exc:  # noqa: BLE001
            C.banner(safe_error_summary("读取发货任务", exc))
            return
        shippable = [r for r in rows if min(r["stock"], r["qty"]) > 0]
        C.kpi_row([("本页未完成订单", len(rows), "", "info"),
                   ("有库存可发", len(shippable), "支持部分发货", "ok")], min_w=140)
        if truncated:
            st.caption(f"结果超过 {_QUEUE_PAGE_SIZE} 条；本页仅显示最靠前的任务，请处理后刷新。")
        for r in rows:
            available = max(0, min(int(r["stock"]), int(r["qty"])))
            ok = available > 0
            tag = f"✅ 本次最多可发 {available}" if ok else "⛔ 无库存"
            with C.card(f'{r["so_id"]} · 物料 {r["material_id"]} 待发 {r["qty"]}，库存 {r["stock"]}（{tag}）'):
                c1, c2 = st.columns([3, 2])
                q = c1.number_input(
                    "发货数量", min_value=1, max_value=max(1, available),
                    value=max(1, available), key=f"dq_{r['so_id']}_{r['material_id']}",
                    disabled=not ok,
                )
                if c2.button("发起发货", key=f"dn_{r['so_id']}_{r['material_id']}", disabled=not ok):
                    try:
                        res = execute_action(
                            "create_delivery",
                            {"so_id": r["so_id"], "material_id": r["material_id"], "qty": int(q)},
                            user=u,
                            approve=False,
                        )
                    except Exception as exc:  # noqa: BLE001
                        C.banner(safe_error_summary("发起发货", exc))
                    else:
                        _show(res)


def _show(res):
    if res.get("status") == "pending_approval":
        st.warning(f"已进入待审批（去『Action 审批台』批准）：{res.get('message')}")
    elif res.get("ok"):
        st.success(res.get("message"))
    else:
        st.error(res.get("error", "失败"))
