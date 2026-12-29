package com.wms.warehouse;

import com.wms.audit.AuditService;
import com.wms.common.BusinessException;
import com.wms.security.RequestContext;
import java.util.List;
import java.util.Map;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 唯一库存服务：三域（仓储/采购/生产）所有库存变动的唯一入口。
 *
 * 一致性硬保障：
 * 1. request_id + (goods_id, location_id, batch_no) 唯一键实现幂等重放；
 * 2. 条件 UPDATE（qty + delta >= 0）防止并发超卖与负库存；
 * 3. version 乐观锁 + 事务原子提交，库存与流水、审计同事务；
 * 4. 冻结量独立校验 qty - frozen_qty >= delta，不影响可用库存真相。
 */
@Service
public class InventoryService {
    private final JdbcTemplate jdbc;
    private final AuditService audit;

    public InventoryService(JdbcTemplate jdbc, AuditService audit) {
        this.jdbc = jdbc;
        this.audit = audit;
    }

    public record StockChange(
            String requestId, String documentType, Long documentId, String documentNo,
            Long warehouseId, Long goodsId, Long locationId, String batchNo,
            long deltaQty, String reason) {}

    @Transactional
    public Map<String, Object> apply(StockChange ch) {
        RequestContext.Actor actor = RequestContext.require();
        if (ch.requestId() == null || ch.requestId().isBlank()) {
            throw new BusinessException(400, "库存变动必须携带 request_id 幂等键");
        }
        String batch = ch.batchNo() == null ? "" : ch.batchNo();
        List<Map<String, Object>> replay = jdbc.queryForList("""
                SELECT qty_after, ledger_id FROM warehouse.inventory_ledger
                WHERE request_id = ? AND goods_id = ? AND location_id = ? AND batch_no = ?
                """, ch.requestId(), ch.goodsId(), ch.locationId(), batch);
        if (!replay.isEmpty()) {
            return Map.of("idempotentReplay", true, "qtyAfter", replay.get(0).get("QTY_AFTER"));
        }

        ensureSlot(ch.warehouseId(), ch.goodsId(), ch.locationId(), batch);
        Map<String, Object> before = jdbc.queryForMap("""
                SELECT qty, version FROM warehouse.inventory
                WHERE warehouse_id = ? AND goods_id = ? AND location_id = ? AND batch_no = ?
                """, ch.warehouseId(), ch.goodsId(), ch.locationId(), batch);
        long qtyBefore = ((Number) before.get("qty")).longValue();
        long version = ((Number) before.get("version")).longValue();
        long qtyAfter = qtyBefore + ch.deltaQty();
        if (qtyAfter < 0) {
            throw new BusinessException(409, "库存不足，禁止负库存出库（当前可用 " + qtyBefore + "）");
        }

        int affected = jdbc.update("""
                UPDATE warehouse.inventory
                SET qty = qty + ?, version = version + 1, update_time = CURRENT_TIMESTAMP
                WHERE warehouse_id = ? AND goods_id = ? AND location_id = ? AND batch_no = ?
                  AND version = ? AND qty + ? >= 0
                """, ch.deltaQty(), ch.warehouseId(), ch.goodsId(), ch.locationId(), batch,
                version, ch.deltaQty());
        if (affected != 1) {
            throw new BusinessException(409, "库存并发冲突，请重试");
        }
        jdbc.update("""
                INSERT INTO warehouse.inventory_ledger
                    (request_id, user_id, document_type, document_id, document_no,
                     warehouse_id, goods_id, location_id, batch_no, delta_qty, qty_before, qty_after, reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, ch.requestId(), actor.userId(), ch.documentType(), ch.documentId(), ch.documentNo(),
                ch.warehouseId(), ch.goodsId(), ch.locationId(), batch, ch.deltaQty(),
                qtyBefore, qtyAfter, ch.reason());
        audit.log(ch.documentType(), ch.documentId(), ch.documentNo(), "stock_change",
                null, null, version, version + 1, actor, ch.requestId(),
                "delta=" + ch.deltaQty() + "; " + (ch.reason() == null ? "" : ch.reason()));
        return Map.of("idempotentReplay", false, "qtyBefore", qtyBefore, "qtyAfter", qtyAfter, "version", version + 1);
    }

    @Transactional
    public Map<String, Object> freeze(long warehouseId, long goodsId, long locationId, String batchNo,
                                      long deltaQty, String requestId) {
        RequestContext.require();
        if (deltaQty <= 0) {
            throw new BusinessException(400, "冻结数量必须大于 0");
        }
        String batch = batchNo == null ? "" : batchNo;
        ensureSlot(warehouseId, goodsId, locationId, batch);
        int affected = jdbc.update("""
                UPDATE warehouse.inventory SET frozen_qty = frozen_qty + ?, version = version + 1
                WHERE warehouse_id = ? AND goods_id = ? AND location_id = ? AND batch_no = ?
                  AND qty - frozen_qty >= ?
                """, deltaQty, warehouseId, goodsId, locationId, batch, deltaQty);
        if (affected != 1) {
            throw new BusinessException(409, "可用库存不足，无法冻结");
        }
        return Map.of("frozenDelta", deltaQty, "requestId", requestId == null ? "" : requestId);
    }

    private void ensureSlot(Long warehouseId, Long goodsId, Long locationId, String batch) {
        int exists = jdbc.queryForObject("""
                SELECT COUNT(*) FROM warehouse.inventory
                WHERE warehouse_id = ? AND goods_id = ? AND location_id = ? AND batch_no = ?
                """, Integer.class, warehouseId, goodsId, locationId, batch);
        if (exists == 0) {
            try {
                jdbc.update("""
                        INSERT INTO warehouse.inventory (warehouse_id, goods_id, location_id, batch_no, qty, frozen_qty, version)
                        VALUES (?, ?, ?, ?, 0, 0, 0)
                        """, warehouseId, goodsId, locationId, batch);
            } catch (org.springframework.dao.DuplicateKeyException ignored) {
                // 并发首次插入同一库存槽位，由另一方创建，本事务继续使用
            }
        }
    }

    public List<Map<String, Object>> query(Long goodsId, Long warehouseId) {
        String sql = """
                SELECT i.inventory_id AS inventoryId, i.warehouse_id AS warehouseId,
                       i.goods_id AS goodsId, g.goods_name AS goodsName, i.location_id AS locationId,
                       i.batch_no AS batchNo, i.qty, i.frozen_qty AS frozenQty,
                       (i.qty - i.frozen_qty) AS availableQty, i.version,
                       CASE WHEN i.qty <= g.safety_stock THEN 1 ELSE 0 END AS lowStock
                FROM warehouse.inventory i JOIN warehouse.goods g ON i.goods_id = g.goods_id
                WHERE 1 = 1
                """;
        java.util.List<Object> args = new java.util.ArrayList<>();
        if (goodsId != null) { sql += " AND i.goods_id = ?"; args.add(goodsId); }
        if (warehouseId != null) { sql += " AND i.warehouse_id = ?"; args.add(warehouseId); }
        return jdbc.queryForList(sql + " ORDER BY i.goods_id, i.warehouse_id", args.toArray());
    }

    public List<Map<String, Object>> ledger(Long goodsId, int limit) {
        return jdbc.queryForList("""
                SELECT ledger_id AS ledgerId, request_id AS requestId, document_type AS documentType,
                       document_no AS documentNo, goods_id AS goodsId, delta_qty AS deltaQty,
                       qty_before AS qtyBefore, qty_after AS qtyAfter, reason, create_time AS createTime
                FROM warehouse.inventory_ledger
                WHERE (? IS NULL OR goods_id = ?)
                ORDER BY ledger_id DESC LIMIT ?
                """, goodsId, goodsId, Math.min(Math.max(limit, 1), 200));
    }
}
