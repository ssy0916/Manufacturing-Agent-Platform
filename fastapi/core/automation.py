"""企微端 AI 自动化业务域公共逻辑：单号生成、询价捕获、结构化物料绑定、订单与应收应付联动。

所有写操作均在 engine.begin() 事务内完成，遵循项目既有约定：
- request_id 幂等由唯一约束保障（重复请求返回首次结果或明确冲突）；
- 库存数量只在既有 core/stock.py 维护，本模块不直接改写 inventory / warehouse_inventory；
- 识别与解析只产生候选，正式业务单据需人工确认或管理员操作。
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from agent.document_parser import parse_inquiry_document
from agent.material import match_materials
from ai_algo.ranking import load_supplier_history, rank_quotes
from core.database import ReadSessionLocal
from core.wecom import WecomError, send_supplier_inquiry

_PREFIX_TABLE = {
    "XJ": ("inquiry_order", "inquiry_no"),
    "XJG": ("supplier_inquiry", "si_no"),
    "XS": ("sales_order", "sales_order_no"),
    "CG": ("trade_purchase_order", "po_no"),
    "YS": ("receivable", "ar_no"),
    "YF": ("payable", "ap_no"),
    "JS": ("settlement_record", "settle_no"),
    "DZ": ("account_statement", "statement_no"),
}


def next_biz_no(conn: Connection, prefix: str) -> str:
    """按前缀 + 日期 + 4 位流水生成业务单号（事务内调用，避免并发重号）。"""
    table, column = _PREFIX_TABLE[prefix]
    day = datetime.now().strftime("%Y%m%d")
    pattern = f"{prefix}{day}%"
    row = conn.execute(
        text(f"SELECT MAX({column}) FROM {table} WHERE {column} LIKE :pattern"),
        {"pattern": pattern},
    ).scalar()
    seq = int(str(row)[-4:]) + 1 if row else 1
    return f"{prefix}{day}{seq:04d}"


def exists_row(conn: Connection, table: str, column: str, value: Any) -> bool:
    """表内主键/唯一字段存在性检查（表名与列名仅由内部常量调用，杜绝注入）。"""
    return bool(conn.execute(text(f"SELECT 1 FROM {table} WHERE {column} = :v LIMIT 1"), {"v": value}).first())


def bind_materials(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把提取出的物料行绑定到商品目录，补齐 goods_id / 规格 / 置信度。"""
    if not items:
        return []
    with ReadSessionLocal() as db:
        for item in items:
            query = " ".join(str(item.get(k) or "") for k in ("material", "spec", "unit")).strip()
            candidates = match_materials(db, query) if query else []
            best = candidates[0] if candidates else None
            item["goodsId"] = best["goodsId"] if best else None
            item["goodsName"] = best.get("goodsName") if best else item.get("material")
            item["spec"] = item.get("spec") or (best.get("spec") if best else "")
            item["confidence"] = float(best["confidence"]) if best else 0.0
            item["candidates"] = candidates[:3]
            item["requiresConfirmation"] = best is None or float(best["confidence"]) < 0.85
    return items


def parse_and_bind(*, ocr_text: str = "", file_name: str = "", content_base64: str | None = None,
                   engine: str | None = None) -> dict[str, Any]:
    """解析询价资料并绑定商品目录，返回可落库的结构化结果。"""
    parsed = parse_inquiry_document(
        ocr_text=ocr_text, file_name=file_name, content_base64=content_base64, engine=engine,
    )
    parsed["items"] = bind_materials(parsed["items"])
    return parsed


def capture_inbound_message(
    conn: Connection,
    *,
    external_user_id: str | None,
    customer_id: int | None,
    msg_type: str,
    content: str,
    media_id: str | None = None,
    file_name: str | None = None,
    wecom_msg_id: str | None = None,
    raw_json: str | None = None,
    content_base64: str | None = None,
    ocr_text: str = "",
    operator: str = "wecom",
    parse_now: bool = True,
) -> dict[str, Any]:
    """捕获一条企微/回放客户消息 → 落 wecom_message + inquiry_order + inquiry_item。"""
    # 用外部联系人 ID 反查 CRM 联系人 → 客户 ID
    if customer_id is None and external_user_id:
        row = conn.execute(
            text("SELECT customer_id FROM crm_contact WHERE wecom_external_user_id = :ext LIMIT 1"),
            {"ext": external_user_id},
        ).first()
        if row:
            customer_id = int(row[0])
    if not raw_json:
        raw_json = json.dumps(
            {"externalUserId": external_user_id, "msgType": msg_type, "content": content,
             "mediaId": media_id, "fileName": file_name, "msgId": wecom_msg_id},
            ensure_ascii=False,
        )
    msg_res = conn.execute(
        text("""
            INSERT INTO wecom_message
                (external_user_id, customer_id, msg_type, content, media_id, file_name, status, raw_json)
            VALUES (:ext, :cid, :mtype, :content, :mid, :fname, 0, :raw)
        """),
        {"ext": external_user_id, "cid": customer_id, "mtype": msg_type,
         "content": content[:10000], "mid": media_id, "fname": file_name, "raw": raw_json},
    )
    wecom_msg_pk = int(msg_res.lastrowid)

    inquiry_no = next_biz_no(conn, "XJ")
    file_type_hint = "pdf" if (file_name or "").lower().endswith(".pdf") else (
        "image" if msg_type == "image" or (file_name or "").lower().endswith((".png", ".jpg", ".jpeg")) else "text"
    )
    res = conn.execute(
        text("""
            INSERT INTO inquiry_order
                (inquiry_no, source, customer_id, external_user_id, wecom_msg_id,
                 raw_text, file_name, file_type, status, create_by)
            VALUES (:no, 'wecom', :cid, :ext, :msgid, :raw, :fname, :ftype, 0, :actor)
        """),
        {"no": inquiry_no, "cid": customer_id, "ext": external_user_id,
         "msgid": wecom_msg_id, "raw": (ocr_text or content)[:10000],
         "fname": file_name, "ftype": file_type_hint, "actor": operator},
    )
    inquiry_id = int(res.lastrowid)
    conn.execute(
        text("UPDATE wecom_message SET inquiry_id = :iid WHERE msg_id = :mid"),
        {"iid": inquiry_id, "mid": wecom_msg_pk},
    )

    parsed = None
    if parse_now:
        try:
            parsed = parse_and_bind(
                ocr_text=ocr_text or (content if msg_type == "text" else ""),
                file_name=file_name or "",
                content_base64=content_base64,
            )
            for line_no, item in enumerate(parsed["items"], start=1):
                conn.execute(
                    text("""
                        INSERT INTO inquiry_item
                            (inquiry_id, line_no, raw_text, goods_id, goods_name, spec, qty, unit, confidence)
                        VALUES (:iid, :ln, :raw, :gid, :gname, :spec, :qty, :unit, :conf)
                    """),
                    {"iid": inquiry_id, "ln": line_no, "raw": str(item.get("rawText") or "")[:500],
                     "gid": item.get("goodsId"), "gname": str(item.get("goodsName") or "")[:150],
                     "spec": str(item.get("spec") or "")[:150], "qty": int(item.get("qty") or 1),
                     "unit": str(item.get("unit") or "")[:20], "conf": float(item.get("confidence") or 0)},
                )
            conn.execute(text("UPDATE inquiry_order SET status = 1 WHERE inquiry_id = :iid"), {"iid": inquiry_id})
            conn.execute(text("UPDATE wecom_message SET status = 1 WHERE msg_id = :mid"), {"mid": wecom_msg_pk})
        except Exception:
            # 解析引擎不可用不阻断消息捕获，保留 inquiry_order 为待识别状态供人工重试
            parsed = None

    return {
        "wecomMessageId": wecom_msg_pk,
        "inquiryId": inquiry_id,
        "inquiryNo": inquiry_no,
        "customerId": customer_id,
        "parsed": parsed,
    }


def dispatch_supplier_inquiries(
    conn: Connection,
    inquiry_id: int,
    supplier_ids: list[int],
    channel: str = "mock",
) -> list[dict[str, Any]]:
    """按已识别物料行自动向候选供应商发起询价（企微/模拟渠道），落 supplier_inquiry 表。"""
    if channel not in ("wecom", "mock"):
        raise ValueError("channel 仅支持 wecom 或 mock")
    rows = conn.execute(
        text("""SELECT i.line_no, i.goods_name, i.spec, i.qty, i.unit, g.goods_name AS catalog_name
                FROM inquiry_item i LEFT JOIN goods g ON i.goods_id = g.goods_id
                WHERE i.inquiry_id = :iid ORDER BY i.line_no"""),
        {"iid": inquiry_id},
    ).mappings().fetchall()
    if not rows:
        raise ValueError("询价单尚无已识别物料明细，请先执行 AI 识别")
    lines = "; ".join(
        f"{r['catalog_name'] or r['goods_name'] or '物料'}{('/' + r['spec']) if r['spec'] else ''} "
        f"{r['qty']}{r['unit'] or ''}"
        for r in rows
    )
    results: list[dict[str, Any]] = []
    for sid in supplier_ids:
        supplier = conn.execute(
            text("SELECT supplier_id, supplier_name, contact FROM supplier WHERE supplier_id = :sid AND status = 1"),
            {"sid": sid},
        ).mappings().first()
        if not supplier:
            raise ValueError(f"供应商 {sid} 不存在或已停用")
        si_no = next_biz_no(conn, "XJG")
        text_body = f"【自动询价 {si_no}】请报以下物料含税单价与交期：{lines}"
        try:
            send_result = send_supplier_inquiry(
                supplier["supplier_name"], text_body, target=supplier["contact"], channel=channel,
            )
            sent = bool(send_result.get("sent"))
        except WecomError as exc:
            if channel == "wecom":
                raise ValueError(str(exc)) from exc
            send_result = {"sent": False, "channel": "mock", "payload": {"error": str(exc)}}
            sent = False
        conn.execute(
            text("""
                INSERT INTO supplier_inquiry (si_no, inquiry_id, supplier_id, channel, status, send_payload, sent_at)
                VALUES (:no, :iid, :sid, :ch, :st, :payload, :sent_at)
            """),
            {"no": si_no, "iid": inquiry_id, "sid": sid, "ch": channel,
             "st": 1 if sent else 0, "payload": json.dumps(send_result, ensure_ascii=False),
             "sent_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S") if sent else None},
        )
        results.append({"siNo": si_no, "supplierId": sid, "supplierName": supplier["supplier_name"],
                        "channel": channel, "sent": sent})
    conn.execute(text("UPDATE inquiry_order SET status = 2 WHERE inquiry_id = :iid"), {"iid": inquiry_id})
    return results


def compare_quotes(
    conn: Connection,
    inquiry_id: int,
    *,
    strategy: str = "lowest_price",
    profile: str | None = None,
    weights: dict[str, float] | None = None,
    history: dict[int, dict] | None = None,
) -> list[dict[str, Any]]:
    """按物料行对比所有供应商报价。

    - strategy=lowest_price（默认）：保持既有最低价、价差与同价优先交期短的规则，零回归；
    - strategy=multi_feature：按价格竞争力/交货周期/历史质量/历史履约四特征加权排序，
      返回得分明细、加权贡献与相对最低价的溢价，可指定权重档位 profile 或自定义 weights。
    """
    if strategy not in ("lowest_price", "multi_feature"):
        raise ValueError("strategy 仅支持 lowest_price 或 multi_feature")
    quote_rows = conn.execute(
        text("""
            SELECT q.quote_id, q.supplier_id, q.goods_id, q.unit_price, q.lead_days,
                   s.supplier_name, i.goods_name, i.spec, i.qty, i.unit
            FROM supplier_quote q
            JOIN supplier s ON q.supplier_id = s.supplier_id
            JOIN inquiry_order io ON io.inquiry_id = q.inquiry_id
            LEFT JOIN inquiry_item i ON i.inquiry_id = q.inquiry_id AND i.goods_id = q.goods_id
            WHERE q.inquiry_id = :iid
            ORDER BY q.goods_id, q.unit_price, q.lead_days
        """),
        {"iid": inquiry_id},
    ).mappings().fetchall()
    if not quote_rows:
        raise ValueError("该询价单尚无供应商报价，无法比价")

    grouped: dict[int, list[dict[str, Any]]] = {}
    goods_meta: dict[int, dict[str, Any]] = {}
    for row in quote_rows:
        gid = int(row["goods_id"])
        grouped.setdefault(gid, []).append({
            "quoteId": int(row["quote_id"]), "supplierId": int(row["supplier_id"]),
            "supplierName": row["supplier_name"], "unitPrice": float(row["unit_price"]),
            "leadDays": int(row["lead_days"] or 0),
        })
        goods_meta[gid] = {"goodsName": row["goods_name"], "spec": row["spec"],
                           "qty": row["qty"], "unit": row["unit"]}
    if strategy == "multi_feature" and history is None:
        history = load_supplier_history()

    results: list[dict[str, Any]] = []
    for gid, quotes in grouped.items():
        extra: dict[str, Any] = {}
        if strategy == "lowest_price":
            # 同价时按交期升序，交期也相同则按报价 ID 稳定排序（既有规则）
            ranked = sorted(quotes, key=lambda q: (q["unitPrice"], q["leadDays"], q["quoteId"]))
            best = ranked[0]
            lowest = best["unitPrice"]
            highest = ranked[-1]["unitPrice"]
            recommended_price = lowest
            detail_rows = ranked
        else:
            ranking = rank_quotes(quotes, strategy="multi_feature", profile=profile, weights=weights, history=history)
            ranked = ranking["quotes"]
            best = ranked[0]
            lowest = float(ranking["lowestPrice"])
            highest = float(ranking["highestPrice"])
            recommended_price = float(best["unitPrice"])
            detail_rows = ranked
            extra = {
                "profile": ranking["profile"],
                "weights": ranking["weights"],
                "lowestPriceSupplierId": ranking["lowestPriceSupplierId"],
                "pricePremiumPctVsLowest": ranking["pricePremiumPctVsLowest"],
            }
        conn.execute(text("DELETE FROM comparison_result WHERE inquiry_id = :iid AND goods_id = :gid"),
                     {"iid": inquiry_id, "gid": gid})
        conn.execute(
            text("""
                INSERT INTO comparison_result
                    (inquiry_id, goods_id, recommended_supplier_id, recommended_price,
                     lowest_price, highest_price, price_spread, quote_count, detail_json)
                VALUES (:iid, :gid, :sid, :price, :low, :high, :spread, :cnt, :detail)
            """),
            {"iid": inquiry_id, "gid": gid, "sid": best["supplierId"], "price": recommended_price,
             "low": lowest, "high": highest, "spread": round(highest - lowest, 2),
             "cnt": len(ranked), "detail": json.dumps(detail_rows, ensure_ascii=False)},
        )
        item_result = {
            "inquiryId": inquiry_id, "goodsId": gid,
            "goodsName": goods_meta[gid]["goodsName"],
            "spec": goods_meta[gid]["spec"],
            "qty": goods_meta[gid]["qty"], "unit": goods_meta[gid]["unit"],
            "strategy": strategy,
            "recommendedSupplierId": best["supplierId"],
            "recommendedSupplierName": best["supplierName"],
            "recommendedPrice": recommended_price, "lowestPrice": lowest, "highestPrice": highest,
            "priceSpread": round(highest - lowest, 2), "quoteCount": len(ranked),
            "quotes": ranked,
        }
        item_result.update(extra)
        results.append(item_result)
    conn.execute(text("UPDATE inquiry_order SET status = 3 WHERE inquiry_id = :iid"), {"iid": inquiry_id})
    return results


def generate_orders_from_comparison(
    conn: Connection,
    inquiry_id: int,
    *,
    customer_id: int,
    warehouse_id: int,
    sale_prices: dict[int, float],
    operator: str = "admin",
    credit_days: int = 15,
) -> dict[str, Any]:
    """由比价结果生成销售订单 + 按推荐供应商拆分采购订单，并生成应收/应付挂账单。"""
    inquiry = conn.execute(
        text("SELECT inquiry_id, customer_id FROM inquiry_order WHERE inquiry_id = :iid"),
        {"iid": inquiry_id},
    ).mappings().first()
    if not inquiry:
        raise ValueError("询价单不存在")
    comparison = conn.execute(
        text("""
            SELECT c.*, i.qty, i.unit, g.goods_name
            FROM comparison_result c
            LEFT JOIN inquiry_item i ON i.inquiry_id = c.inquiry_id AND i.goods_id = c.goods_id
            LEFT JOIN goods g ON c.goods_id = g.goods_id
            WHERE c.inquiry_id = :iid ORDER BY c.goods_id
        """),
        {"iid": inquiry_id},
    ).mappings().fetchall()
    if not comparison:
        raise ValueError("询价单尚未完成比价")
    if not exists_row(conn, "customer", "customer_id", customer_id):
        raise ValueError("客户不存在")
    if not exists_row(conn, "warehouse", "warehouse_id", warehouse_id):
        raise ValueError("仓库不存在")

    # 销售订单
    so_no = next_biz_no(conn, "XS")
    so_total = Decimal("0")
    so_lines: list[tuple[int, int, Decimal, Decimal]] = []
    for row in comparison:
        gid = int(row["goods_id"])
        qty = int(row["qty"] or 1)
        unit_price = Decimal(str(sale_prices.get(gid, 0)))
        if unit_price <= 0:
            raise ValueError(f"商品 {gid} 缺少有效销售单价")
        amount = unit_price * qty
        so_total += amount
        so_lines.append((gid, qty, unit_price, amount))
    so_id = int(conn.execute(
        text("""
            INSERT INTO sales_order (sales_order_no, inquiry_id, customer_id, warehouse_id,
                                     total_amount, status, create_by)
            VALUES (:no, :iid, :cid, :wid, :total, 1, :actor)
        """),
        {"no": so_no, "iid": inquiry_id, "cid": customer_id, "wid": warehouse_id,
         "total": float(so_total), "actor": operator},
    ).lastrowid)
    for gid, qty, price, amount in so_lines:
        conn.execute(
            text("""INSERT INTO sales_order_item (sales_order_id, goods_id, qty, unit_price, amount)
                    VALUES (:so, :gid, :qty, :price, :amount)"""),
            {"so": so_id, "gid": gid, "qty": qty, "price": float(price), "amount": float(amount)},
        )

    # 应收单（销售订单确认即挂账）
    ar_no = next_biz_no(conn, "YS")
    due = (date.today() + timedelta(days=credit_days)).isoformat()
    conn.execute(
        text("""
            INSERT INTO receivable (ar_no, customer_id, source_type, source_id, source_no,
                                    amount, settled_amount, due_date, status)
            VALUES (:no, :cid, 'sales_order', :sid, :sno, :amount, 0, :due, 0)
        """),
        {"no": ar_no, "cid": customer_id, "sid": so_id, "sno": so_no, "amount": float(so_total), "due": due},
    )

    # 采购订单：按推荐供应商分组（同一供应商合并一单），生成应付单
    by_supplier: dict[int, list[dict[str, Any]]] = {}
    for row in comparison:
        sid = int(row["recommended_supplier_id"])
        by_supplier.setdefault(sid, []).append({
            "goods_id": int(row["goods_id"]),
            "qty": int(row["qty"] or 1),
            "unit_price": Decimal(str(row["recommended_price"])),
        })
    po_ids: list[dict[str, Any]] = []
    for sid, lines in by_supplier.items():
        po_no = next_biz_no(conn, "CG")
        total = sum((Decimal(l["unit_price"]) * l["qty"] for l in lines), Decimal("0"))
        po_id = int(conn.execute(
            text("""
                INSERT INTO trade_purchase_order
                    (po_no, inquiry_id, sales_order_id, supplier_id, warehouse_id,
                     total_amount, status, create_by)
                VALUES (:no, :iid, :so, :sid, :wid, :total, 1, :actor)
            """),
            {"no": po_no, "iid": inquiry_id, "so": so_id, "sid": sid,
             "wid": warehouse_id, "total": float(total), "actor": operator},
        ).lastrowid)
        for line in lines:
            conn.execute(
                text("""INSERT INTO trade_purchase_order_item (po_id, goods_id, qty, unit_price, amount)
                        VALUES (:po, :gid, :qty, :price, :amount)"""),
                {"po": po_id, "gid": line["goods_id"], "qty": line["qty"],
                 "price": float(line["unit_price"]), "amount": float(line["unit_price"] * line["qty"])},
            )
        ap_no = next_biz_no(conn, "YF")
        conn.execute(
            text("""
                INSERT INTO payable (ap_no, supplier_id, source_type, source_id, source_no,
                                     amount, settled_amount, due_date, status)
                VALUES (:no, :sid, 'trade_purchase_order', :pid, :pno, :amount, 0, :due, 0)
            """),
            {"no": ap_no, "sid": sid, "pid": po_id, "pno": po_no, "amount": float(total), "due": due},
        )
        po_ids.append({"poId": po_id, "poNo": po_no, "supplierId": sid, "amount": float(total)})

    conn.execute(text("UPDATE inquiry_order SET status = 4 WHERE inquiry_id = :iid"), {"iid": inquiry_id})
    return {
        "salesOrderId": so_id, "salesOrderNo": so_no, "salesAmount": float(so_total),
        "receivableNo": ar_no, "purchaseOrders": po_ids,
    }


def settle_bill(conn: Connection, side: str, bill_id: int, amount: Decimal,
                method: str = "transfer", reference_no: str | None = None,
                operator: str = "admin") -> dict[str, Any]:
    """核销应收/应付单（部分或全额），事务内条件更新防超额核销。"""
    if side not in ("receivable", "payable"):
        raise ValueError("side 仅支持 receivable 或 payable")
    if amount <= 0:
        raise ValueError("核销金额必须大于 0")
    table, id_col, partner_col = (
        ("receivable", "ar_id", "customer_id") if side == "receivable"
        else ("payable", "ap_id", "supplier_id")
    )
    row = conn.execute(
        text(f"SELECT {id_col}, {partner_col}, amount, settled_amount, status FROM {table} WHERE {id_col} = :id"),
        {"id": bill_id},
    ).mappings().first()
    if not row:
        raise ValueError("应收/应付单不存在")
    remaining = Decimal(str(row["amount"])) - Decimal(str(row["settled_amount"]))
    if amount > remaining:
        raise ValueError(f"核销金额超过未核销余额 {remaining}")
    new_settled = Decimal(str(row["settled_amount"])) + amount
    new_status = 2 if new_settled >= Decimal(str(row["amount"])) else 1
    conn.execute(
        text(f"UPDATE {table} SET settled_amount = :s, status = :st WHERE {id_col} = :id AND status != 2"),
        {"s": float(new_settled), "st": new_status, "id": bill_id},
    )
    settle_no = next_biz_no(conn, "JS")
    conn.execute(
        text("""
            INSERT INTO settlement_record (settle_no, side, bill_id, amount, method, reference_no, create_by)
            VALUES (:no, :side, :bid, :amount, :method, :ref, :actor)
        """),
        {"no": settle_no, "side": side, "bid": bill_id, "amount": float(amount),
         "method": method, "ref": reference_no, "actor": operator},
    )
    return {"settleNo": settle_no, "side": side, "billId": bill_id,
            "settledAmount": float(new_settled), "status": new_status}


def build_statement(conn: Connection, side: str, partner_id: int,
                    period_start: date, period_end: date) -> dict[str, Any]:
    """按期间汇总客户/供应商应收应付发生额、已核销额与挂账余额，生成对账单。"""
    if side not in ("receivable", "payable"):
        raise ValueError("side 仅支持 receivable 或 payable")
    table, partner_col = (
        ("receivable", "customer_id") if side == "receivable" else ("payable", "supplier_id")
    )
    row = conn.execute(
        text(f"""
            SELECT COALESCE(SUM(amount), 0) AS total, COALESCE(SUM(settled_amount), 0) AS settled
            FROM {table}
            WHERE {partner_col} = :pid AND date(create_time) BETWEEN :start AND :end
        """),
        {"pid": partner_id, "start": period_start.isoformat(), "end": period_end.isoformat()},
    ).mappings().first()
    total = Decimal(str(row["total"]))
    settled = Decimal(str(row["settled"]))
    balance = total - settled
    statement_no = next_biz_no(conn, "DZ")
    sid = int(conn.execute(
        text("""
            INSERT INTO account_statement
                (statement_no, side, partner_type, partner_id, period_start, period_end,
                 total_amount, settled_amount, balance, status)
            VALUES (:no, :side, :ptype, :pid, :start, :end, :total, :settled, :balance, 1)
        """),
        {"no": statement_no, "side": side,
         "ptype": "customer" if side == "receivable" else "supplier",
         "pid": partner_id, "start": period_start.isoformat(), "end": period_end.isoformat(),
         "total": float(total), "settled": float(settled), "balance": float(balance)},
    ).lastrowid)
    return {"statementId": sid, "statementNo": statement_no, "side": side,
            "partnerId": partner_id, "totalAmount": float(total),
            "settledAmount": float(settled), "balance": float(balance)}
