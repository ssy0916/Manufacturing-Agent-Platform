package com.wms.procurement;

import com.wms.audit.AuditService;
import com.wms.common.BusinessException;
import com.wms.document.DocumentService;
import com.wms.security.RequestContext;
import java.math.BigDecimal;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 采购域业务服务：采购申请、采购订单、供应商、到货预约、供应商评估。
 *
 * 业务边界硬规则：采购负责采购订单与供应商交付，仓储负责实际收货验收与入库；
 * 到货验收只生成 status=0 入库草稿交仓储域审核执行，本域绝不直接改动库存。
 */
@Service
public class ProcurementService {
    private final JdbcTemplate jdbc;
    private final DocumentService documents;
    private final AuditService audit;

    public ProcurementService(JdbcTemplate jdbc, DocumentService documents, AuditService audit) {
        this.jdbc = jdbc;
        this.documents = documents;
        this.audit = audit;
    }

    public record SupplierBody(String supplierName, String supplierCode, String contactName, String contactPhone) {}
    public record RequestBody(Long goodsId, Long qty, Long warehouseId, String requiredDate, String reason) {}
    public record OrderBody(Long supplierId, Long requestId, Long goodsId, Long qty,
                            Double unitPrice, Long warehouseId, String requestKey) {}
    public record ArrivalBody(Long orderId, Long expectedQty, String arrivalTime) {}
    public record ReceiveBody(Long receivedQty, Long locationId, String batchNo, String requestKey) {}
    public record EvaluationBody(Long supplierId, Long orderId, Double onTimeRate, Double qualityRate, String comment) {}

    // ---------- 供应商与评估 ----------
    public List<Map<String, Object>> listSuppliers() {
        RequestContext.require();
        return jdbc.queryForList("""
                SELECT supplier_id AS supplierId, supplier_name AS supplierName, supplier_code AS supplierCode,
                       contact_name AS contactName, contact_phone AS contactPhone,
                       qualification_status AS qualificationStatus, score FROM procurement.supplier ORDER BY supplier_id
                """);
    }

    @Transactional
    public Map<String, Object> createSupplier(SupplierBody body) {
        RequestContext.requireRole("admin");
        if (body.supplierName() == null || body.supplierCode() == null) {
            throw new BusinessException(400, "供应商名称与编码不能为空");
        }
        try {
            jdbc.update("""
                    INSERT INTO procurement.supplier (supplier_name, supplier_code, contact_name, contact_phone)
                    VALUES (?, ?, ?, ?)
                    """, body.supplierName(), body.supplierCode(), body.contactName(), body.contactPhone());
        } catch (org.springframework.dao.DuplicateKeyException ex) {
            throw new BusinessException(409, "供应商编码已存在");
        }
        long id = jdbc.queryForObject("SELECT supplier_id FROM procurement.supplier WHERE supplier_code = ?", Long.class, body.supplierCode());
        return Map.of("supplierId", id, "supplierCode", body.supplierCode());
    }

    @Transactional
    public Map<String, Object> evaluate(EvaluationBody body) {
        RequestContext.requireRole("admin");
        double onTime = body.onTimeRate() == null ? 100.0 : body.onTimeRate();
        double quality = body.qualityRate() == null ? 100.0 : body.qualityRate();
        if (onTime < 0 || onTime > 100 || quality < 0 || quality > 100) {
            throw new BusinessException(400, "准时率与合格率必须在 0~100 之间");
        }
        BigDecimal score = BigDecimal.valueOf(onTime * 0.6 + quality * 0.4).setScale(2, java.math.RoundingMode.HALF_UP);
        jdbc.update("""
                INSERT INTO procurement.supplier_evaluation
                    (supplier_id, order_id, on_time_rate, quality_rate, score, comment)
                VALUES (?, ?, ?, ?, ?, ?)
                """, body.supplierId(), body.orderId(), onTime, quality, score, body.comment());
        jdbc.update("UPDATE procurement.supplier SET score = ? WHERE supplier_id = ?", score, body.supplierId());
        return Map.of("supplierId", body.supplierId(), "score", score);
    }

    public List<Map<String, Object>> listEvaluations() {
        RequestContext.require();
        return jdbc.queryForList("""
                SELECT evaluation_id AS evaluationId, supplier_id AS supplierId, order_id AS orderId,
                       on_time_rate AS onTimeRate, quality_rate AS qualityRate, score, comment, create_time AS createTime
                FROM procurement.supplier_evaluation ORDER BY evaluation_id DESC LIMIT 100
                """);
    }

    // ---------- 采购申请 ----------
    @Transactional
    public Map<String, Object> createRequest(RequestBody body) {
        RequestContext.Actor actor = RequestContext.require();
        if (body.goodsId() == null || body.qty() == null || body.qty() <= 0 || body.warehouseId() == null) {
            throw new BusinessException(400, "采购申请需要商品、数量与仓库");
        }
        String no = "PR" + java.time.LocalDateTime.now().format(java.time.format.DateTimeFormatter.ofPattern("yyyyMMddHHmmss"))
                + "-" + UUID.randomUUID().toString().substring(0, 6);
        jdbc.update("""
                INSERT INTO procurement.purchase_request
                    (request_no, goods_id, qty, warehouse_id, required_date, reason, status, version, create_by)
                VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?)
                """, no, body.goodsId(), body.qty(), body.warehouseId(), body.requiredDate(), body.reason(), actor.username());
        long id = jdbc.queryForObject("SELECT request_id FROM procurement.purchase_request WHERE request_no = ?", Long.class, no);
        audit.log("purchase_request", id, no, "create_draft", null, 0, null, 0L, actor, null, "创建采购申请草稿");
        return Map.of("requestId", id, "requestNo", no, "status", 0);
    }

    @Transactional
    public Map<String, Object> transitionRequest(long id, int to) {
        RequestContext.Actor actor = RequestContext.require();
        Map<String, Object> row = jdbc.queryForMap("SELECT request_no, status, version FROM procurement.purchase_request WHERE request_id = ?", id);
        int from = ((Number) row.get("status")).intValue();
        long ver = ((Number) row.get("version")).longValue();
        assertRequestTransition(from, to);
        jdbc.update("UPDATE procurement.purchase_request SET status = ?, version = version + 1 WHERE request_id = ? AND version = ?",
                to, id, ver);
        audit.log("purchase_request", id, String.valueOf(row.get("request_no")), "transition", from, to, ver, ver + 1, actor, null, "采购申请状态流转");
        return Map.of("requestId", id, "fromStatus", from, "toStatus", to);
    }

    private void assertRequestTransition(int from, int to) {
        boolean ok = (from == 0 && (to == 1 || to == 9))
                || (from == 1 && (to == 2 || to == 9))
                || (from == 2 && to == 3);
        if (!ok) throw new BusinessException(409, "采购申请不允许从 " + from + " 流转到 " + to);
    }

    public List<Map<String, Object>> listRequests(Integer status) {
        RequestContext.require();
        return jdbc.queryForList("""
                SELECT request_id AS requestId, request_no AS requestNo, goods_id AS goodsId, qty,
                       warehouse_id AS warehouseId, required_date AS requiredDate, reason, status, version,
                       create_by AS createBy, create_time AS createTime
                FROM procurement.purchase_request WHERE (? IS NULL OR status = ?)
                ORDER BY request_id DESC LIMIT 100
                """, status, status);
    }

    // ---------- 采购订单 ----------
    @Transactional
    public Map<String, Object> createOrder(OrderBody body) {
        RequestContext.Actor actor = RequestContext.requireRole("admin");
        if (body.supplierId() == null || body.goodsId() == null || body.qty() == null || body.qty() <= 0 || body.warehouseId() == null) {
            throw new BusinessException(400, "采购订单需要供应商、商品、数量与仓库");
        }
        Integer supplierCount = jdbc.queryForObject("SELECT COUNT(*) FROM procurement.supplier WHERE supplier_id = ?", Integer.class, body.supplierId());
        if (supplierCount == null || supplierCount == 0) {
            throw new BusinessException(400, "供应商不存在");
        }
        String key = body.requestKey() != null && !body.requestKey().isBlank() ? body.requestKey() : "po-" + UUID.randomUUID();
        List<Map<String, Object>> replay = jdbc.queryForList("SELECT order_id, order_no FROM procurement.purchase_order WHERE request_key = ?", key);
        if (!replay.isEmpty()) {
            return Map.of("idempotentReplay", true, "orderId", replay.get(0).get("order_id"), "orderNo", replay.get(0).get("order_no"));
        }
        String no = "PO" + java.time.LocalDateTime.now().format(java.time.format.DateTimeFormatter.ofPattern("yyyyMMddHHmmss"))
                + "-" + UUID.randomUUID().toString().substring(0, 6);
        jdbc.update("""
                INSERT INTO procurement.purchase_order
                    (order_no, supplier_id, request_id, goods_id, qty, unit_price, warehouse_id,
                     status, version, request_key, create_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
                """, no, body.supplierId(), body.requestId(), body.goodsId(), body.qty(), body.unitPrice(),
                body.warehouseId(), key, actor.username());
        long id = jdbc.queryForObject("SELECT order_id FROM procurement.purchase_order WHERE order_no = ?", Long.class, no);
        audit.log("purchase_order", id, no, "create_draft", null, 0, null, 0L, actor, key, "创建采购订单草稿");
        return Map.of("idempotentReplay", false, "orderId", id, "orderNo", no, "status", 0);
    }

    @Transactional
    public Map<String, Object> transitionOrder(long id, int to) {
        RequestContext.Actor actor = RequestContext.require();
        Map<String, Object> row = jdbc.queryForMap("SELECT order_no, status, version FROM procurement.purchase_order WHERE order_id = ?", id);
        int from = ((Number) row.get("status")).intValue();
        long ver = ((Number) row.get("version")).longValue();
        boolean ok = (from == 0 && (to == 1 || to == 9))
                || (from == 1 && (to == 2 || to == 9))
                || (from == 2 && to == 3)
                || (from == 3 && to == 4);
        if (!ok) throw new BusinessException(409, "采购订单不允许从 " + from + " 流转到 " + to);
        jdbc.update("UPDATE procurement.purchase_order SET status = ?, version = version + 1 WHERE order_id = ? AND version = ?", to, id, ver);
        audit.log("purchase_order", id, String.valueOf(row.get("order_no")), "transition", from, to, ver, ver + 1, actor, null, "采购订单状态流转");
        return Map.of("orderId", id, "fromStatus", from, "toStatus", to);
    }

    public List<Map<String, Object>> listOrders(Integer status) {
        RequestContext.require();
        return jdbc.queryForList("""
                SELECT o.order_id AS orderId, o.order_no AS orderNo, o.supplier_id AS supplierId,
                       s.supplier_name AS supplierName, o.request_id AS requestId, o.goods_id AS goodsId,
                       o.qty, o.unit_price AS unitPrice, o.warehouse_id AS warehouseId, o.status, o.version,
                       o.create_by AS createBy, o.create_time AS createTime
                FROM procurement.purchase_order o JOIN procurement.supplier s ON o.supplier_id = s.supplier_id
                WHERE (? IS NULL OR o.status = ?) ORDER BY o.order_id DESC LIMIT 100
                """, status, status);
    }

    // ---------- 到货预约与验收（只建入库草稿，不改库存） ----------
    @Transactional
    public Map<String, Object> createArrival(ArrivalBody body) {
        RequestContext.requireRole("admin");
        Map<String, Object> order = jdbc.queryForMap("""
                SELECT order_id, supplier_id, warehouse_id, goods_id, qty, status
                FROM procurement.purchase_order WHERE order_id = ?
                """, body.orderId());
        int status = ((Number) order.get("status")).intValue();
        if (status < 3) {
            throw new BusinessException(409, "采购订单尚未审核发货，不能预约到货");
        }
        String no = "AR" + java.time.LocalDateTime.now().format(java.time.format.DateTimeFormatter.ofPattern("yyyyMMddHHmmss"))
                + "-" + UUID.randomUUID().toString().substring(0, 6);
        jdbc.update("""
                INSERT INTO procurement.arrival_appointment
                    (appointment_no, order_id, supplier_id, warehouse_id, goods_id, expected_qty, arrival_time, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0)
                """, no, body.orderId(), order.get("supplier_id"), order.get("warehouse_id"), order.get("goods_id"),
                body.expectedQty() == null ? order.get("qty") : body.expectedQty(), body.arrivalTime());
        long id = jdbc.queryForObject("SELECT appointment_id FROM procurement.arrival_appointment WHERE appointment_no = ?", Long.class, no);
        return Map.of("appointmentId", id, "appointmentNo", no, "status", 0);
    }

    @Transactional
    public Map<String, Object> receiveArrival(long appointmentId, ReceiveBody body) {
        RequestContext.requireRole("admin");
        Map<String, Object> ap = jdbc.queryForMap("""
                SELECT appointment_no, order_id, warehouse_id, goods_id, expected_qty, status
                FROM procurement.arrival_appointment WHERE appointment_id = ?
                """, appointmentId);
        if (((Number) ap.get("status")).intValue() >= 2) {
            throw new BusinessException(409, "该到货预约已验收");
        }
        long qty = body.receivedQty() == null ? ((Number) ap.get("expected_qty")).longValue() : body.receivedQty();
        if (qty <= 0) throw new BusinessException(400, "验收数量必须大于 0");
        String key = body.requestKey() != null && !body.requestKey().isBlank()
                ? body.requestKey() : "arrival-" + appointmentId + ":" + UUID.randomUUID();
        // 采购验收只生成仓储入库草稿；库存变动由仓储域审核执行，保证库存真相唯一
        Map<String, Object> draft = documents.createDraft(new DocumentService.CreateDraftBody(
                "stock_in", 1, ((Number) ap.get("order_id")).longValue(),
                ((Number) ap.get("warehouse_id")).longValue(),
                List.of(new DocumentService.DraftItem(((Number) ap.get("goods_id")).longValue(), qty,
                        body.locationId(), body.batchNo() == null ? "" : body.batchNo(), null)),
                key, "采购到货验收草稿 " + ap.get("appointment_no")));
        jdbc.update("""
                UPDATE procurement.arrival_appointment SET received_qty = ?, status = 2 WHERE appointment_id = ?
                """, qty, appointmentId);
        return Map.of("appointmentId", appointmentId, "draftDocumentId", draft.get("documentId"),
                "draftDocumentNo", draft.get("documentNo"), "note", "入库草稿待仓储审核执行，当前未改动库存");
    }

    public List<Map<String, Object>> listArrivals() {
        RequestContext.require();
        return jdbc.queryForList("""
                SELECT appointment_id AS appointmentId, appointment_no AS appointmentNo, order_id AS orderId,
                       supplier_id AS supplierId, warehouse_id AS warehouseId, goods_id AS goodsId,
                       expected_qty AS expectedQty, received_qty AS receivedQty, arrival_time AS arrivalTime, status
                FROM procurement.arrival_appointment ORDER BY appointment_id DESC LIMIT 100
                """);
    }

    /** 基于低库存生成采购补货建议（只读，含推荐供应商评分）。 */
    public List<Map<String, Object>> suggestPurchase(Long goodsId) {
        RequestContext.require();
        return jdbc.queryForList("""
                SELECT g.goods_id AS goodsId, g.goods_name AS goodsName, g.safety_stock AS safetyStock,
                       COALESCE(SUM(i.qty - i.frozen_qty), 0) AS availableQty,
                       GREATEST(g.safety_stock * 2 - COALESCE(SUM(i.qty - i.frozen_qty), 0), 0) AS suggestedQty
                FROM warehouse.goods g LEFT JOIN warehouse.inventory i ON g.goods_id = i.goods_id
                WHERE (? IS NULL OR g.goods_id = ?)
                GROUP BY g.goods_id, g.goods_name, g.safety_stock
                HAVING COALESCE(SUM(i.qty - i.frozen_qty), 0) <= g.safety_stock
                ORDER BY (g.safety_stock - COALESCE(SUM(i.qty - i.frozen_qty), 0)) DESC
                """, goodsId, goodsId);
    }
}
