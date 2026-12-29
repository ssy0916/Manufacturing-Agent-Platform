package com.wms;

import static org.junit.jupiter.api.Assertions.*;

import com.wms.common.BusinessException;
import com.wms.document.DocumentService;
import com.wms.procurement.ProcurementService;
import com.wms.production.ProductionService;
import com.wms.security.RequestContext;
import com.wms.warehouse.InventoryService;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.ActiveProfiles;

/** 阶段 4 采购/生产域端到端验收：核心断言是「库存真相唯一，跨域只建草稿」。 */
@SpringBootTest
@ActiveProfiles("test")
class ProcurementProductionTest {
    @Autowired ProcurementService procurement;
    @Autowired ProductionService production;
    @Autowired DocumentService documents;
    @Autowired InventoryService inventory;
    @Autowired JdbcTemplate jdbc;

    @BeforeEach
    void setUp() {
        RequestContext.set(new RequestContext.Actor(1L, "admin", "admin"));
        jdbc.update("DELETE FROM production.material_issue");
        jdbc.update("DELETE FROM production.completion_inbound");
        jdbc.update("DELETE FROM production.production_order");
        jdbc.update("DELETE FROM production.production_plan");
        jdbc.update("DELETE FROM production.bom");
        jdbc.update("DELETE FROM production.capacity_advice");
        jdbc.update("DELETE FROM procurement.arrival_appointment");
        jdbc.update("DELETE FROM procurement.supplier_evaluation");
        jdbc.update("DELETE FROM procurement.purchase_order");
        jdbc.update("DELETE FROM procurement.purchase_request");
        jdbc.update("DELETE FROM procurement.supplier");
        jdbc.update("DELETE FROM warehouse.inventory_ledger");
        jdbc.update("DELETE FROM warehouse.stock_document_item");
        jdbc.update("DELETE FROM warehouse.stock_document");
        jdbc.update("DELETE FROM warehouse.inventory");
        jdbc.update("DELETE FROM system.audit_log");
        jdbc.update("MERGE INTO warehouse.warehouse (warehouse_id, warehouse_name, warehouse_code) KEY(warehouse_id) VALUES (1, '主仓', 'WH01')");
        jdbc.update("MERGE INTO warehouse.goods (goods_id, goods_name, goods_code, safety_stock) KEY(goods_id) VALUES (10, '原料A', 'G10', 5)");
        jdbc.update("MERGE INTO warehouse.goods (goods_id, goods_name, goods_code, safety_stock) KEY(goods_id) VALUES (20, '成品B', 'G20', 2)");
        jdbc.update("MERGE INTO warehouse.area (area_id, warehouse_id, area_name) KEY(area_id) VALUES (1, 1, 'A区')");
        jdbc.update("MERGE INTO warehouse.location (location_id, area_id, location_code) KEY(location_id) VALUES (100, 1, 'A-01')");
    }

    @AfterEach
    void tearDown() {
        RequestContext.clear();
    }

    private long qtyOf(long goodsId) {
        List<Map<String, Object>> rows = inventory.query(goodsId, 1L);
        return rows.isEmpty() ? 0L : ((Number) rows.get(0).get("qty")).longValue();
    }

    @Test
    void procurementArrivalCreatesInboundDraftAndStockChangesOnlyOnWarehouseExecution() {
        Map<String, Object> supplier = procurement.createSupplier(
                new ProcurementService.SupplierBody("优质供应商", "SUP01", "张三", "13800000000"));
        long supplierId = ((Number) supplier.get("supplierId")).longValue();
        Map<String, Object> request = procurement.createRequest(
                new ProcurementService.RequestBody(10L, 30L, 1L, null, "低库存补货"));
        long requestId = ((Number) request.get("requestId")).longValue();
        procurement.transitionRequest(requestId, 1);
        procurement.transitionRequest(requestId, 2);
        String key = "po-" + UUID.randomUUID();
        Map<String, Object> order = procurement.createOrder(
                new ProcurementService.OrderBody(supplierId, requestId, 10L, 30L, 12.5, 1L, key));
        assertEquals(false, order.get("idempotentReplay"));
        assertEquals(true, procurement.createOrder(
                new ProcurementService.OrderBody(supplierId, requestId, 10L, 30L, 12.5, 1L, key))
                .get("idempotentReplay"));
        long orderId = ((Number) order.get("orderId")).longValue();
        procurement.transitionOrder(orderId, 1);
        procurement.transitionOrder(orderId, 2);
        procurement.transitionOrder(orderId, 3);
        Map<String, Object> arrival = procurement.createArrival(
                new ProcurementService.ArrivalBody(orderId, 30L, null));
        long arrivalId = ((Number) arrival.get("appointmentId")).longValue();

        Map<String, Object> receive = procurement.receiveArrival(
                arrivalId, new ProcurementService.ReceiveBody(30L, 100L, "B1", null));
        long draftId = ((Number) receive.get("draftDocumentId")).longValue();
        assertEquals(0L, qtyOf(10L), "采购验收只生成入库草稿，不得直接改动库存");

        documents.transition(draftId, 1, "submit");
        documents.transition(draftId, 2, "audit");
        documents.execute(draftId);
        assertEquals(30L, qtyOf(10L));

        procurement.evaluate(new ProcurementService.EvaluationBody(supplierId, orderId, 90.0, 80.0, "交付稳定"));
        assertEquals(86.00, ((Number) jdbc.queryForObject(
                "SELECT score FROM procurement.supplier WHERE supplier_id = ?", Number.class, supplierId)).doubleValue(), 0.01);
    }

    @Test
    void productionIssueAndCompletionCreateDraftsWithoutDirectStockMutation() {
        production.upsertBom(new ProductionService.BomBody(20L, 10L, 2.0));
        assertEquals(1, production.listBoms(20L).size());
        Map<String, Object> plan = production.createPlan(new ProductionService.PlanBody(20L, 10L, null, null));
        production.transitionPlan(((Number) plan.get("planId")).longValue(), 1);
        Map<String, Object> order = production.createOrder(
                new ProductionService.OrderBody(((Number) plan.get("planId")).longValue(), 20L, 10L, 1L, null));
        long orderId = ((Number) order.get("orderId")).longValue();
        production.transitionOrder(orderId, 1);

        Map<String, Object> explode = production.explodeBom(20L, 10L).get(0);
        assertEquals(20.0, ((Number) explode.get("requiredQty")).doubleValue(), 0.01);

        Map<String, Object> issue = production.createMaterialIssue(
                new ProductionService.IssueBody(orderId, 10L, 4L, 1L, 100L, "", null));
        assertNotNull(issue.get("draftDocumentNo"));
        Map<String, Object> completion = production.createCompletion(
                new ProductionService.CompletionBody(orderId, 10L, 1L, 100L, "", null));
        assertNotNull(completion.get("draftDocumentNo"));
        assertEquals(0L, qtyOf(20L), "生产完工只建草稿，库存由仓储审核执行后才变化");

        long completionDocId = ((Number) completion.get("draftDocumentId")).longValue();
        documents.transition(completionDocId, 1, "submit");
        documents.transition(completionDocId, 2, "audit");
        documents.execute(completionDocId);
        assertEquals(10L, qtyOf(20L));

        assertFalse(production.capacityAdvice(20L).isEmpty());
    }

    @Test
    void mcpAndBusinessServicesRejectUnauthenticatedContext() {
        RequestContext.clear();
        assertThrows(BusinessException.class, () -> procurement.listOrders(null));
        assertThrows(BusinessException.class, () -> production.listPlans(null));
        assertThrows(BusinessException.class, () -> procurement.suggestPurchase(null));
    }
}
