package com.wms.warehouse;

import com.wms.audit.AuditService;
import com.wms.common.BusinessException;
import com.wms.security.RequestContext;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 旧库（SQLite）→ PostgreSQL 迁移与一致性核对服务。
 *
 * 设计边界：
 * 1. snapshot() 返回 PG 侧可比对快照（主数据、按商品+仓库汇总的库存、流水统计、单据统计），
 *    供 scripts/migrate_to_postgres.py 做只读核对；
 * 2. importLegacy() 只做「缺失即补」的幂等导入，绝不覆盖 PG 已有真相，也不绕过唯一库存服务
 *    制造新的库存变动；所有导入在单一事务内完成并记录审计；
 * 3. 幂等键沿用业务唯一键（warehouse_code / goods_code / location_code / 库存槽位 /
 *    request_id+槽位 / document_no），重复执行安全。
 */
@Service
public class ReconciliationService {
    private final JdbcTemplate jdbc;
    private final AuditService audit;

    public ReconciliationService(JdbcTemplate jdbc, AuditService audit) {
        this.jdbc = jdbc;
        this.audit = audit;
    }

    public Map<String, Object> snapshot() {
        RequestContext.requireRole("admin");
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("warehouses", jdbc.queryForList("""
                SELECT warehouse_id AS warehouseId, warehouse_code AS warehouseCode,
                       warehouse_name AS warehouseName FROM warehouse.warehouse ORDER BY warehouse_id
                """));
        result.put("goods", jdbc.queryForList("""
                SELECT goods_id AS goodsId, goods_code AS goodsCode, goods_name AS goodsName,
                       unit, safety_stock AS safetyStock FROM warehouse.goods ORDER BY goods_id
                """));
        result.put("inventory", jdbc.queryForList("""
                SELECT goods_id AS goodsId, warehouse_id AS warehouseId,
                       SUM(qty) AS qty, SUM(frozen_qty) AS frozenQty
                FROM warehouse.inventory
                GROUP BY goods_id, warehouse_id ORDER BY goods_id, warehouse_id
                """));
        result.put("ledger", jdbc.queryForMap("""
                SELECT COUNT(*) AS count, COALESCE(MAX(ledger_id), 0) AS maxId,
                       COALESCE(SUM(delta_qty), 0) AS sumDelta FROM warehouse.inventory_ledger
                """));
        result.put("documents", jdbc.queryForMap("""
                SELECT COUNT(*) AS count FROM warehouse.stock_document
                """));
        return result;
    }

    public record LegacyWarehouse(Long warehouseId, String warehouseCode, String warehouseName) {}
    public record LegacyArea(Long areaId, Long warehouseId, String areaCode, String areaName) {}
    public record LegacyLocation(Long locationId, Long areaId, String locationCode) {}
    public record LegacyGoods(Long goodsId, String goodsCode, String goodsName, String unit, Integer safetyStock) {}
    public record LegacyInventory(Long warehouseId, Long goodsId, Long locationId, String batchNo,
                                  long qty, long frozenQty) {}
    public record LegacyLedger(String requestId, Long userId, String documentType, Long documentId,
                               String documentNo, Long warehouseId, Long goodsId, Long locationId,
                               String batchNo, long deltaQty, long qtyBefore, long qtyAfter, String reason) {}
    public record LegacyDocument(String documentNo, String documentType, Integer bizType, Long bizId,
                                 Long warehouseId, long totalQty, Integer status, String createBy,
                                 String requestId, String remark) {}
    public record ImportBody(
            List<LegacyWarehouse> warehouses, List<LegacyArea> areas, List<LegacyLocation> locations,
            List<LegacyGoods> goods, List<LegacyInventory> inventory, List<LegacyLedger> ledger,
            List<LegacyDocument> documents) {}

    @Transactional
    public Map<String, Object> importLegacy(ImportBody body) {
        RequestContext.Actor actor = RequestContext.requireRole("admin");
        if (body == null) throw new BusinessException(400, "迁移载荷不能为空");
        Map<String, Integer> inserted = new LinkedHashMap<>();
        Map<String, Integer> skipped = new LinkedHashMap<>();

        inserted.put("warehouses", insertEach(body.warehouses(), w -> {
            if (exists("SELECT COUNT(*) FROM warehouse.warehouse WHERE warehouse_code = ?", w.warehouseCode())) {
                return false;
            }
            jdbc.update("""
                    INSERT INTO warehouse.warehouse (warehouse_id, warehouse_code, warehouse_name, status)
                    VALUES (?, ?, ?, 1)
                    """, w.warehouseId(), w.warehouseCode(), w.warehouseName());
            return true;
        }));
        skipped.put("warehouses", size(body.warehouses()) - inserted.get("warehouses"));

        inserted.put("areas", insertEach(body.areas(), a -> {
            if (exists("SELECT COUNT(*) FROM warehouse.area WHERE warehouse_id = ? AND area_name = ?",
                    a.warehouseId(), a.areaName())) return false;
            jdbc.update("INSERT INTO warehouse.area (area_id, warehouse_id, area_name) VALUES (?, ?, ?)",
                    a.areaId(), a.warehouseId(), a.areaName());
            return true;
        }));
        skipped.put("areas", size(body.areas()) - inserted.get("areas"));

        inserted.put("locations", insertEach(body.locations(), l -> {
            if (exists("SELECT COUNT(*) FROM warehouse.location WHERE location_code = ?", l.locationCode())) return false;
            jdbc.update("INSERT INTO warehouse.location (location_id, area_id, location_code) VALUES (?, ?, ?)",
                    l.locationId(), l.areaId(), l.locationCode());
            return true;
        }));
        skipped.put("locations", size(body.locations()) - inserted.get("locations"));

        inserted.put("goods", insertEach(body.goods(), g -> {
            if (exists("SELECT COUNT(*) FROM warehouse.goods WHERE goods_code = ?", g.goodsCode())) return false;
            jdbc.update("""
                    INSERT INTO warehouse.goods (goods_id, goods_code, goods_name, unit, safety_stock, status)
                    VALUES (?, ?, ?, ?, ?, 1)
                    """, g.goodsId(), g.goodsCode(), g.goodsName(),
                    g.unit() == null ? "件" : g.unit(), g.safetyStock() == null ? 0 : g.safetyStock());
            return true;
        }));
        skipped.put("goods", size(body.goods()) - inserted.get("goods"));

        inserted.put("inventory", insertEach(body.inventory(), i -> {
            String batch = i.batchNo() == null ? "" : i.batchNo();
            if (exists("""
                    SELECT COUNT(*) FROM warehouse.inventory
                    WHERE warehouse_id = ? AND goods_id = ? AND location_id = ? AND batch_no = ?
                    """, i.warehouseId(), i.goodsId(), i.locationId(), batch)) return false;
            // 目标库已有该槽位流水说明业务已运行，禁止用旧库快照覆盖真实库存
            if (exists("""
                    SELECT COUNT(*) FROM warehouse.inventory_ledger
                    WHERE goods_id = ? AND location_id = ? AND batch_no = ?
                    """, i.goodsId(), i.locationId(), batch)) return false;
            jdbc.update("""
                    INSERT INTO warehouse.inventory
                        (warehouse_id, goods_id, location_id, batch_no, qty, frozen_qty, version)
                    VALUES (?, ?, ?, ?, ?, ?, 0)
                    """, i.warehouseId(), i.goodsId(), i.locationId(), batch, i.qty(), i.frozenQty());
            return true;
        }));
        skipped.put("inventory", size(body.inventory()) - inserted.get("inventory"));

        inserted.put("ledger", insertEach(body.ledger(), l -> {
            String batch = l.batchNo() == null ? "" : l.batchNo();
            if (l.qtyBefore() + l.deltaQty() != l.qtyAfter()) {
                throw new BusinessException(400, "迁移流水前后数量不守恒: " + l.requestId());
            }
            if (exists("""
                    SELECT COUNT(*) FROM warehouse.inventory_ledger
                    WHERE request_id = ? AND goods_id = ? AND location_id = ? AND batch_no = ?
                    """, l.requestId(), l.goodsId(), l.locationId(), batch)) return false;
            jdbc.update("""
                    INSERT INTO warehouse.inventory_ledger
                        (request_id, user_id, document_type, document_id, document_no,
                         warehouse_id, goods_id, location_id, batch_no, delta_qty,
                         qty_before, qty_after, reason)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, l.requestId(), l.userId() == null ? 1 : l.userId(),
                    l.documentType(), l.documentId(), l.documentNo(),
                    l.warehouseId(), l.goodsId(), l.locationId(), batch,
                    l.deltaQty(), l.qtyBefore(), l.qtyAfter(), l.reason());
            return true;
        }));
        skipped.put("ledger", size(body.ledger()) - inserted.get("ledger"));

        inserted.put("documents", insertEach(body.documents(), d -> {
            if (exists("SELECT COUNT(*) FROM warehouse.stock_document WHERE document_no = ?", d.documentNo())) return false;
            jdbc.update("""
                    INSERT INTO warehouse.stock_document
                        (document_no, document_type, biz_type, biz_id, warehouse_id, total_qty,
                         status, version, request_id, create_by, remark)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                    """, d.documentNo(), d.documentType(), d.bizType() == null ? 0 : d.bizType(),
                    d.bizId(), d.warehouseId(), d.totalQty(),
                    d.status() == null ? 0 : d.status(), d.requestId(),
                    d.createBy() == null ? "migration" : d.createBy(), d.remark());
            return true;
        }));
        skipped.put("documents", size(body.documents()) - inserted.get("documents"));

        audit.log("migration", 0L, "legacy-sqlite", "import", null, null, null, null, actor,
                "migration-import", "inserted=" + inserted + "; skipped=" + skipped);
        return Map.of("inserted", inserted, "skipped", skipped);
    }

    private boolean exists(String sql, Object... args) {
        Integer count = jdbc.queryForObject(sql, Integer.class, args);
        return count != null && count > 0;
    }

    private int size(List<?> list) {
        return list == null ? 0 : list.size();
    }

    private <T> int insertEach(List<T> rows, java.util.function.Predicate<T> insert) {
        int count = 0;
        if (rows == null) return 0;
        for (T row : rows) {
            try {
                if (insert.test(row)) count++;
            } catch (org.springframework.dao.DuplicateKeyException ignored) {
                // 并发导入时由另一方已插入，按幂等跳过
            }
        }
        return count;
    }
}
