package com.wms.document;

import com.wms.audit.AuditService;
import com.wms.common.BusinessException;
import com.wms.security.RequestContext;
import com.wms.warehouse.InventoryService;
import java.time.format.DateTimeFormatter;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/** 单据引擎：草稿幂等创建、状态机流转、执行时通过唯一库存服务变更库存。 */
@Service
public class DocumentService {
    private static final DateTimeFormatter NO_FMT = DateTimeFormatter.ofPattern("yyyyMMddHHmmss");
    private final JdbcTemplate jdbc;
    private final AuditService audit;
    private final InventoryService inventory;

    public DocumentService(JdbcTemplate jdbc, AuditService audit, InventoryService inventory) {
        this.jdbc = jdbc;
        this.audit = audit;
        this.inventory = inventory;
    }

    public record DraftItem(Long goodsId, Long qty, Long locationId, String batchNo, Double price) {}
    public record CreateDraftBody(String documentType, Integer bizType, Long bizId, Long warehouseId,
                                  List<DraftItem> itemList, String requestId, String remark) {}

    @Transactional
    public Map<String, Object> createDraft(CreateDraftBody body) {
        RequestContext.Actor actor = RequestContext.require();
        if (body.documentType() == null || body.warehouseId() == null
                || body.itemList() == null || body.itemList().isEmpty()) {
            throw new BusinessException(400, "单据类型、仓库与明细不能为空");
        }
        String requestId = body.requestId() != null && !body.requestId().isBlank()
                ? body.requestId() : "doc-" + UUID.randomUUID();
        List<Map<String, Object>> replay = jdbc.queryForList(
                "SELECT document_id, document_no, status FROM warehouse.stock_document WHERE request_id = ?", requestId);
        if (!replay.isEmpty()) {
            return Map.of("idempotentReplay", true, "documentId", replay.get(0).get("document_id"),
                    "documentNo", replay.get(0).get("document_no"));
        }
        String prefix = switch (body.documentType()) {
            case "stock_in", "completion_inbound" -> "RK";
            case "stock_out", "material_issue" -> "CK";
            default -> "DJ";
        };
        String no = prefix + java.time.LocalDateTime.now().format(NO_FMT) + "-" + UUID.randomUUID().toString().substring(0, 6);
        long totalQty = body.itemList().stream().mapToLong(DraftItem::qty).sum();
        jdbc.update("""
                INSERT INTO warehouse.stock_document
                    (document_no, document_type, biz_type, biz_id, warehouse_id, total_qty,
                     status, version, request_id, create_by, remark)
                VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?)
                """, no, body.documentType(), body.bizType() == null ? 0 : body.bizType(),
                body.bizId(), body.warehouseId(), totalQty, requestId, actor.username(), body.remark());
        long docId = jdbc.queryForObject("SELECT document_id FROM warehouse.stock_document WHERE document_no = ?", Long.class, no);
        insertItems(docId, body.itemList());
        audit.log(body.documentType(), docId, no, "create_draft", null, DocumentStateMachine.DRAFT,
                null, 0L, actor, requestId, "AI/人工创建 status=0 草稿");
        return Map.of("idempotentReplay", false, "documentId", docId, "documentNo", no, "status", 0);
    }

    private void insertItems(long docId, List<DraftItem> items) {
        for (DraftItem item : items) {
            if (item.qty() == null || item.qty() <= 0) {
                throw new BusinessException(400, "明细数量必须大于 0");
            }
            jdbc.update("""
                    INSERT INTO warehouse.stock_document_item (document_id, goods_id, qty, location_id, batch_no, price)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """, docId, item.goodsId(), item.qty(), item.locationId(),
                    item.batchNo() == null ? "" : item.batchNo(), item.price());
        }
    }

    /** 按状态机流转单据状态，乐观锁 version 校验。 */
    @Transactional
    public Map<String, Object> transition(long documentId, int toStatus, String action) {
        RequestContext.Actor actor = RequestContext.require();
        Map<String, Object> doc = jdbc.queryForMap(
                "SELECT document_no, document_type, status, version, warehouse_id FROM warehouse.stock_document WHERE document_id = ?",
                documentId);
        int from = ((Number) doc.get("status")).intValue();
        long version = ((Number) doc.get("version")).longValue();
        DocumentStateMachine.assertTransition(from, toStatus);
        int affected = jdbc.update("""
                UPDATE warehouse.stock_document SET status = ?, version = version + 1, update_time = CURRENT_TIMESTAMP
                WHERE document_id = ? AND version = ?
                """, toStatus, documentId, version);
        if (affected != 1) {
            throw new BusinessException(409, "单据已被他人修改，请刷新后重试");
        }
        audit.log(String.valueOf(doc.get("document_type")), documentId, String.valueOf(doc.get("document_no")),
                action, from, toStatus, version, version + 1, actor, null, "状态机流转");
        return Map.of("documentId", documentId, "fromStatus", from, "toStatus", toStatus, "version", version + 1);
    }

    /** 执行已审核单据：逐行调用唯一库存服务，库存与流水、审计同事务。 */
    @Transactional
    public Map<String, Object> execute(long documentId) {
        RequestContext.requireRole("admin");
        Map<String, Object> doc = jdbc.queryForMap(
                "SELECT document_no, document_type, status, version, warehouse_id FROM warehouse.stock_document WHERE document_id = ?",
                documentId);
        int from = ((Number) doc.get("status")).intValue();
        DocumentStateMachine.assertTransition(from, DocumentStateMachine.EXECUTED);
        String docType = String.valueOf(doc.get("document_type"));
        String docNo = String.valueOf(doc.get("document_no"));
        long warehouseId = ((Number) doc.get("warehouse_id")).longValue();
        boolean inbound = docType.equals("stock_in") || docType.equals("completion_inbound");
        List<Map<String, Object>> items = jdbc.queryForList("""
                SELECT goods_id, qty, location_id, batch_no FROM warehouse.stock_document_item WHERE document_id = ?
                """, documentId);
        for (int i = 0; i < items.size(); i++) {
            Map<String, Object> item = items.get(i);
            long qty = ((Number) item.get("qty")).longValue();
            inventory.apply(new InventoryService.StockChange(
                    docNo + ":" + i, docType, documentId, docNo, warehouseId,
                    ((Number) item.get("goods_id")).longValue(),
                    ((Number) item.get("location_id")).longValue(),
                    String.valueOf(item.get("batch_no") == null ? "" : item.get("batch_no")),
                    inbound ? qty : -qty, "单据执行 " + docNo));
        }
        return transition(documentId, DocumentStateMachine.EXECUTED, "execute");
    }

    public List<Map<String, Object>> list(String documentType, Integer status) {
        return jdbc.queryForList("""
                SELECT document_id AS documentId, document_no AS documentNo, document_type AS documentType,
                       warehouse_id AS warehouseId, total_qty AS totalQty, status, version,
                       request_id AS requestId, create_by AS createBy, remark, create_time AS createTime
                FROM warehouse.stock_document
                WHERE (? IS NULL OR document_type = ?) AND (? IS NULL OR status = ?)
                ORDER BY document_id DESC LIMIT 100
                """, documentType, documentType, status, status);
    }

    public Map<String, Object> detail(long documentId) {
        List<Map<String, Object>> head = jdbc.queryForList("""
                SELECT document_id AS documentId, document_no AS documentNo, document_type AS documentType,
                       warehouse_id AS warehouseId, total_qty AS totalQty, status, version,
                       request_id AS requestId, create_by AS createBy, remark, create_time AS createTime
                FROM warehouse.stock_document WHERE document_id = ?
                """, documentId);
        if (head.isEmpty()) {
            throw new BusinessException(404, "单据不存在");
        }
        return Map.of("header", head.get(0), "items", jdbc.queryForList("""
                SELECT item_id AS itemId, goods_id AS goodsId, qty, location_id AS locationId,
                       batch_no AS batchNo, price FROM warehouse.stock_document_item WHERE document_id = ?
                """, documentId));
    }
}
