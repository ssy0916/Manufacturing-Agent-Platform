package com.wms.production;

import com.wms.audit.AuditService;
import com.wms.common.BusinessException;
import com.wms.document.DocumentService;
import com.wms.security.RequestContext;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 生产域业务服务：BOM、生产计划、生产工单、领料、完工入库、产能建议。
 *
 * 业务边界硬规则：生产负责工单与领料需求；实际领料扣减与完工入库由仓储审核执行单据后
 * 经唯一库存服务完成，本域只创建 status=0 草稿，绝不维护库存副本。
 */
@Service
public class ProductionService {
    private final JdbcTemplate jdbc;
    private final DocumentService documents;
    private final AuditService audit;

    public ProductionService(JdbcTemplate jdbc, DocumentService documents, AuditService audit) {
        this.jdbc = jdbc;
        this.documents = documents;
        this.audit = audit;
    }

    public record BomBody(Long productGoodsId, Long materialGoodsId, Double usageQty) {}
    public record PlanBody(Long productGoodsId, Long planQty, String startDate, String endDate) {}
    public record OrderBody(Long planId, Long productGoodsId, Long qty, Long warehouseId, String requestKey) {}
    public record IssueBody(Long orderId, Long goodsId, Long qty, Long warehouseId, Long locationId,
                            String batchNo, String requestKey) {}
    public record CompletionBody(Long orderId, Long qty, Long warehouseId, Long locationId,
                                 String batchNo, String requestKey) {}

    // ---------- BOM 与物料需求展开 ----------
    @Transactional
    public Map<String, Object> upsertBom(BomBody body) {
        RequestContext.requireRole("admin");
        if (body.productGoodsId() == null || body.materialGoodsId() == null
                || body.usageQty() == null || body.usageQty() <= 0) {
            throw new BusinessException(400, "BOM 需要成品、物料与正向用量");
        }
        Integer exists = jdbc.queryForObject("""
                SELECT COUNT(*) FROM production.bom WHERE product_goods_id = ? AND material_goods_id = ?
                """, Integer.class, body.productGoodsId(), body.materialGoodsId());
        if (exists != null && exists > 0) {
            jdbc.update("""
                    UPDATE production.bom SET usage_qty = ?, version = version + 1, status = 1
                    WHERE product_goods_id = ? AND material_goods_id = ?
                    """, body.usageQty(), body.productGoodsId(), body.materialGoodsId());
        } else {
            try {
                jdbc.update("""
                        INSERT INTO production.bom (product_goods_id, material_goods_id, usage_qty, version, status)
                        VALUES (?, ?, ?, 1, 1)
                        """, body.productGoodsId(), body.materialGoodsId(), body.usageQty());
            } catch (org.springframework.dao.DuplicateKeyException ignored) {
                jdbc.update("""
                        UPDATE production.bom SET usage_qty = ?, version = version + 1, status = 1
                        WHERE product_goods_id = ? AND material_goods_id = ?
                        """, body.usageQty(), body.productGoodsId(), body.materialGoodsId());
            }
        }
        return Map.of("productGoodsId", body.productGoodsId(), "materialGoodsId", body.materialGoodsId(),
                "usageQty", body.usageQty());
    }

    public List<Map<String, Object>> listBoms(Long productGoodsId) {
        RequestContext.require();
        return jdbc.queryForList("""
                SELECT bom_id AS bomId, product_goods_id AS productGoodsId, material_goods_id AS materialGoodsId,
                       usage_qty AS usageQty, version, status
                FROM production.bom WHERE (? IS NULL OR product_goods_id = ?) ORDER BY bom_id
                """, productGoodsId, productGoodsId);
    }

    /** 按 BOM 展开工单物料需求，并结合唯一库存计算缺口。 */
    public List<Map<String, Object>> explodeBom(Long productGoodsId, long qty) {
        RequestContext.require();
        if (qty <= 0) throw new BusinessException(400, "展开数量必须大于 0");
        return jdbc.queryForList("""
                SELECT b.material_goods_id AS materialGoodsId, g.goods_name AS materialName,
                       b.usage_qty * ? AS requiredQty,
                       COALESCE((SELECT SUM(i.qty - i.frozen_qty) FROM warehouse.inventory i
                                 WHERE i.goods_id = b.material_goods_id), 0) AS availableQty,
                       GREATEST(b.usage_qty * ? - COALESCE((SELECT SUM(i.qty - i.frozen_qty)
                                 FROM warehouse.inventory i WHERE i.goods_id = b.material_goods_id), 0), 0) AS shortageQty
                FROM production.bom b JOIN warehouse.goods g ON b.material_goods_id = g.goods_id
                WHERE b.product_goods_id = ? AND b.status = 1
                """, qty, qty, productGoodsId);
    }

    // ---------- 生产计划 ----------
    @Transactional
    public Map<String, Object> createPlan(PlanBody body) {
        RequestContext.Actor actor = RequestContext.require();
        if (body.productGoodsId() == null || body.planQty() == null || body.planQty() <= 0) {
            throw new BusinessException(400, "生产计划需要成品与正向计划量");
        }
        String no = "PP" + java.time.LocalDateTime.now().format(java.time.format.DateTimeFormatter.ofPattern("yyyyMMddHHmmss"))
                + "-" + UUID.randomUUID().toString().substring(0, 6);
        jdbc.update("""
                INSERT INTO production.production_plan
                    (plan_no, product_goods_id, plan_qty, start_date, end_date, status, version, create_by)
                VALUES (?, ?, ?, ?, ?, 0, 0, ?)
                """, no, body.productGoodsId(), body.planQty(), body.startDate(), body.endDate(), actor.username());
        long id = jdbc.queryForObject("SELECT plan_id FROM production.production_plan WHERE plan_no = ?", Long.class, no);
        audit.log("production_plan", id, no, "create_draft", null, 0, null, 0L, actor, null, "创建生产计划草稿");
        return Map.of("planId", id, "planNo", no, "status", 0);
    }

    @Transactional
    public Map<String, Object> transitionPlan(long id, int to) {
        RequestContext.Actor actor = RequestContext.require();
        Map<String, Object> row = jdbc.queryForMap("SELECT plan_no, status, version FROM production.production_plan WHERE plan_id = ?", id);
        int from = ((Number) row.get("status")).intValue();
        long ver = ((Number) row.get("version")).longValue();
        boolean ok = (from == 0 && (to == 1 || to == 9)) || (from == 1 && (to == 2 || to == 9));
        if (!ok) throw new BusinessException(409, "生产计划不允许从 " + from + " 流转到 " + to);
        jdbc.update("UPDATE production.production_plan SET status = ?, version = version + 1 WHERE plan_id = ? AND version = ?", to, id, ver);
        audit.log("production_plan", id, String.valueOf(row.get("plan_no")), "transition", from, to, ver, ver + 1, actor, null, "生产计划状态流转");
        return Map.of("planId", id, "fromStatus", from, "toStatus", to);
    }

    public List<Map<String, Object>> listPlans(Integer status) {
        RequestContext.require();
        return jdbc.queryForList("""
                SELECT plan_id AS planId, plan_no AS planNo, product_goods_id AS productGoodsId, plan_qty AS planQty,
                       start_date AS startDate, end_date AS endDate, status, version, create_by AS createBy, create_time AS createTime
                FROM production.production_plan WHERE (? IS NULL OR status = ?) ORDER BY plan_id DESC LIMIT 100
                """, status, status);
    }

    // ---------- 生产工单 ----------
    @Transactional
    public Map<String, Object> createOrder(OrderBody body) {
        RequestContext.Actor actor = RequestContext.requireRole("admin");
        if (body.productGoodsId() == null || body.qty() == null || body.qty() <= 0 || body.warehouseId() == null) {
            throw new BusinessException(400, "生产工单需要成品、数量与入库仓库");
        }
        String key = body.requestKey() != null && !body.requestKey().isBlank() ? body.requestKey() : "mo-" + UUID.randomUUID();
        List<Map<String, Object>> replay = jdbc.queryForList("SELECT order_id, order_no FROM production.production_order WHERE request_key = ?", key);
        if (!replay.isEmpty()) {
            return Map.of("idempotentReplay", true, "orderId", replay.get(0).get("order_id"), "orderNo", replay.get(0).get("order_no"));
        }
        String no = "MO" + java.time.LocalDateTime.now().format(java.time.format.DateTimeFormatter.ofPattern("yyyyMMddHHmmss"))
                + "-" + UUID.randomUUID().toString().substring(0, 6);
        jdbc.update("""
                INSERT INTO production.production_order
                    (order_no, plan_id, product_goods_id, qty, completed_qty, warehouse_id, status, version, request_key, create_by)
                VALUES (?, ?, ?, ?, 0, ?, 0, 0, ?, ?)
                """, no, body.planId(), body.productGoodsId(), body.qty(), body.warehouseId(), key, actor.username());
        long id = jdbc.queryForObject("SELECT order_id FROM production.production_order WHERE order_no = ?", Long.class, no);
        audit.log("production_order", id, no, "create_draft", null, 0, null, 0L, actor, key, "创建生产工单草稿");
        return Map.of("idempotentReplay", false, "orderId", id, "orderNo", no, "status", 0);
    }

    @Transactional
    public Map<String, Object> transitionOrder(long id, int to) {
        RequestContext.Actor actor = RequestContext.require();
        Map<String, Object> row = jdbc.queryForMap("SELECT order_no, status, version FROM production.production_order WHERE order_id = ?", id);
        int from = ((Number) row.get("status")).intValue();
        long ver = ((Number) row.get("version")).longValue();
        boolean ok = (from == 0 && (to == 1 || to == 9))
                || (from == 1 && (to == 2 || to == 9))
                || (from == 2 && (to == 3 || to == 9))
                || (from == 3 && to == 4);
        if (!ok) throw new BusinessException(409, "生产工单不允许从 " + from + " 流转到 " + to);
        jdbc.update("UPDATE production.production_order SET status = ?, version = version + 1 WHERE order_id = ? AND version = ?", to, id, ver);
        audit.log("production_order", id, String.valueOf(row.get("order_no")), "transition", from, to, ver, ver + 1, actor, null, "生产工单状态流转");
        return Map.of("orderId", id, "fromStatus", from, "toStatus", to);
    }

    public List<Map<String, Object>> listOrders(Integer status) {
        RequestContext.require();
        return jdbc.queryForList("""
                SELECT order_id AS orderId, order_no AS orderNo, plan_id AS planId,
                       product_goods_id AS productGoodsId, qty, completed_qty AS completedQty,
                       warehouse_id AS warehouseId, status, version, create_by AS createBy, create_time AS createTime
                FROM production.production_order WHERE (? IS NULL OR status = ?) ORDER BY order_id DESC LIMIT 100
                """, status, status);
    }

    // ---------- 领料与完工入库（只建草稿，库存由仓储执行） ----------
    @Transactional
    public Map<String, Object> createMaterialIssue(IssueBody body) {
        RequestContext.Actor actor = RequestContext.requireRole("admin");
        Map<String, Object> order = jdbc.queryForMap("SELECT order_no, status, warehouse_id FROM production.production_order WHERE order_id = ?", body.orderId());
        if (((Number) order.get("status")).intValue() < 1) {
            throw new BusinessException(409, "工单尚未下达，不能领料");
        }
        String key = body.requestKey() != null && !body.requestKey().isBlank()
                ? body.requestKey() : "issue-" + body.orderId() + ":" + UUID.randomUUID();
        String no = "LL" + java.time.LocalDateTime.now().format(java.time.format.DateTimeFormatter.ofPattern("yyyyMMddHHmmss"))
                + "-" + UUID.randomUUID().toString().substring(0, 6);
        jdbc.update("""
                INSERT INTO production.material_issue
                    (issue_no, order_id, goods_id, qty, warehouse_id, location_id, batch_no, status, request_key, create_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """, no, body.orderId(), body.goodsId(), body.qty(), body.warehouseId(), body.locationId(),
                body.batchNo() == null ? "" : body.batchNo(), key, actor.username());
        Map<String, Object> draft = documents.createDraft(new DocumentService.CreateDraftBody(
                "material_issue", 2, body.orderId(), body.warehouseId(),
                List.of(new DocumentService.DraftItem(body.goodsId(), body.qty(), body.locationId(),
                        body.batchNo() == null ? "" : body.batchNo(), null)),
                key, "生产领料草稿 " + no));
        return Map.of("issueNo", no, "draftDocumentId", draft.get("documentId"),
                "draftDocumentNo", draft.get("documentNo"), "note", "领料出库草稿待仓储审核执行，当前未扣减库存");
    }

    @Transactional
    public Map<String, Object> createCompletion(CompletionBody body) {
        RequestContext.Actor actor = RequestContext.requireRole("admin");
        Map<String, Object> order = jdbc.queryForMap("""
                SELECT order_no, product_goods_id, status, qty, completed_qty, warehouse_id
                FROM production.production_order WHERE order_id = ?
                """, body.orderId());
        long qty = body.qty() == null ? ((Number) order.get("qty")).longValue() - ((Number) order.get("completed_qty")).longValue() : body.qty();
        if (qty <= 0) throw new BusinessException(400, "完工入库数量必须大于 0");
        String key = body.requestKey() != null && !body.requestKey().isBlank()
                ? body.requestKey() : "completion-" + body.orderId() + ":" + UUID.randomUUID();
        String no = "WG" + java.time.LocalDateTime.now().format(java.time.format.DateTimeFormatter.ofPattern("yyyyMMddHHmmss"))
                + "-" + UUID.randomUUID().toString().substring(0, 6);
        jdbc.update("""
                INSERT INTO production.completion_inbound
                    (completion_no, order_id, product_goods_id, qty, warehouse_id, location_id, batch_no, status, request_key, create_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """, no, body.orderId(), order.get("product_goods_id"), qty, body.warehouseId(), body.locationId(),
                body.batchNo() == null ? "" : body.batchNo(), key, actor.username());
        Map<String, Object> draft = documents.createDraft(new DocumentService.CreateDraftBody(
                "completion_inbound", 3, body.orderId(), body.warehouseId(),
                List.of(new DocumentService.DraftItem(((Number) order.get("product_goods_id")).longValue(), qty,
                        body.locationId(), body.batchNo() == null ? "" : body.batchNo(), null)),
                key, "完工入库草稿 " + no));
        return Map.of("completionNo", no, "draftDocumentId", draft.get("documentId"),
                "draftDocumentNo", draft.get("documentNo"), "note", "完工入库草稿待仓储审核执行，当前未增加成品库存");
    }

    public List<Map<String, Object>> listMaterialIssues() {
        RequestContext.require();
        return jdbc.queryForList("""
                SELECT issue_id AS issueId, issue_no AS issueNo, order_id AS orderId, goods_id AS goodsId,
                       qty, warehouse_id AS warehouseId, location_id AS locationId, batch_no AS batchNo, status
                FROM production.material_issue ORDER BY issue_id DESC LIMIT 100
                """);
    }

    public List<Map<String, Object>> listCompletions() {
        RequestContext.require();
        return jdbc.queryForList("""
                SELECT completion_id AS completionId, completion_no AS completionNo, order_id AS orderId,
                       product_goods_id AS productGoodsId, qty, warehouse_id AS warehouseId,
                       location_id AS locationId, batch_no AS batchNo, status
                FROM production.completion_inbound ORDER BY completion_id DESC LIMIT 100
                """);
    }

    /** 产能建议：基于基准产能与在制/计划负荷计算余量并给出中文建议。 */
    public List<Map<String, Object>> capacityAdvice(Long productGoodsId) {
        RequestContext.require();
        List<Map<String, Object>> rows = jdbc.queryForList("""
                SELECT p.product_goods_id AS productGoodsId, g.goods_name AS productName,
                       COALESCE(SUM(CASE WHEN p.status IN (0, 1) THEN p.plan_qty ELSE 0 END), 0) AS plannedLoad,
                       COALESCE(SUM(CASE WHEN o.status IN (0, 1, 2, 3) THEN o.qty - o.completed_qty ELSE 0 END), 0) AS openOrderLoad
                FROM production.production_plan p LEFT JOIN production.production_order o
                  ON o.plan_id = p.plan_id JOIN warehouse.goods g ON p.product_goods_id = g.goods_id
                WHERE (? IS NULL OR p.product_goods_id = ?)
                GROUP BY p.product_goods_id, g.goods_name
                """, productGoodsId, productGoodsId);
        long baseCapacity = 1000L;
        List<Map<String, Object>> out = new java.util.ArrayList<>();
        for (Map<String, Object> row : rows) {
            long load = ((Number) row.get("plannedLoad")).longValue() + ((Number) row.get("openOrderLoad")).longValue();
            long available = Math.max(0, baseCapacity - load);
            String suggestion = available < baseCapacity * 0.2
                    ? "产能接近饱和，建议推迟新增排产或外协"
                    : "产能充足，可承接新增生产计划";
            jdbc.update("""
                    INSERT INTO production.capacity_advice (product_goods_id, available_capacity, planned_load, suggestion)
                    VALUES (?, ?, ?, ?)
                    """, row.get("productGoodsId"), available, load, suggestion);
            out.add(Map.of("productGoodsId", row.get("productGoodsId"), "productName", row.get("productName"),
                    "availableCapacity", available, "plannedLoad", load, "suggestion", suggestion));
        }
        return out;
    }
}
