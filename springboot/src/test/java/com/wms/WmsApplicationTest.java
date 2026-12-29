package com.wms;

import static org.junit.jupiter.api.Assertions.*;

import com.wms.common.BusinessException;
import com.wms.document.DocumentService;
import com.wms.security.JwtService;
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

/** Flyway 五 schema 迁移、双后端 JWT 互认、唯一库存服务原子性与幂等验收。 */
@SpringBootTest
@ActiveProfiles("test")
class WmsApplicationTest {
    @Autowired JwtService jwtService;
    @Autowired InventoryService inventory;
    @Autowired DocumentService documents;
    @Autowired JdbcTemplate jdbc;

    private RequestContext.Actor actor;

    @BeforeEach
    void setUp() {
        actor = new RequestContext.Actor(1L, "admin", "admin");
        RequestContext.set(actor);
        jdbc.update("DELETE FROM warehouse.inventory_ledger");
        jdbc.update("DELETE FROM warehouse.stock_document_item");
        jdbc.update("DELETE FROM warehouse.stock_document");
        jdbc.update("DELETE FROM warehouse.inventory");
        jdbc.update("DELETE FROM system.audit_log");
        jdbc.update("MERGE INTO warehouse.warehouse (warehouse_id, warehouse_name, warehouse_code) KEY(warehouse_id) VALUES (1, '主仓', 'WH01')");
        jdbc.update("MERGE INTO warehouse.goods (goods_id, goods_name, goods_code, safety_stock) KEY(goods_id) VALUES (10, '测试物料', 'G10', 5)");
        jdbc.update("MERGE INTO warehouse.area (area_id, warehouse_id, area_name) KEY(area_id) VALUES (1, 1, 'A区')");
        jdbc.update("MERGE INTO warehouse.location (location_id, area_id, location_code) KEY(location_id) VALUES (100, 1, 'A-01')");
    }

    @AfterEach
    void tearDown() {
        RequestContext.clear();
    }

    @Test
    void jwtRoundTripMatchesFastApiClaims() {
        String token = jwtService.issue(7L, "admin", "admin");
        RequestContext.Actor parsed = jwtService.parse(token);
        assertEquals(7L, parsed.userId());
        assertEquals("admin", parsed.role());
        assertEquals("admin", parsed.username());
        assertTrue(jwtService.verify(token).containsKey("exp"));
    }

    @Test
    void stockChangeIsAtomicAndIdempotentAndRejectsNegative() {
        String key = "req-" + UUID.randomUUID();
        InventoryService.StockChange in = new InventoryService.StockChange(
                key, "stock_in", 1L, "RK-1", 1L, 10L, 100L, "", 20L, "入库");
        Map<String, Object> first = inventory.apply(in);
        assertEquals(20L, ((Number) first.get("qtyAfter")).longValue());
        assertFalse((Boolean) first.get("idempotentReplay"));

        Map<String, Object> replay = inventory.apply(in);
        assertTrue((Boolean) replay.get("idempotentReplay"));
        assertEquals(20L, ((Number) replay.get("qtyAfter")).longValue());
        assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM warehouse.inventory_ledger WHERE request_id = ?", Integer.class, key));

        BusinessException ex = assertThrows(BusinessException.class, () -> inventory.apply(
                new InventoryService.StockChange("req-out-" + UUID.randomUUID(), "stock_out", 2L, "CK-1",
                        1L, 10L, 100L, "", -25L, "超量出库")));
        assertEquals(409, ex.getCode());
        assertEquals(20L, ((Number) inventory.query(10L, 1L).get(0).get("qty")).longValue());
    }

    @Test
    void documentStateMachineAllowsDraftSubmitAuditExecuteOnly() {
        DocumentService.CreateDraftBody body = new DocumentService.CreateDraftBody(
                "stock_in", 0, null, 1L, List.of(new DocumentService.DraftItem(10L, 12L, 100L, "", null)),
                "draft-" + UUID.randomUUID(), "测试草稿");
        Map<String, Object> draft = documents.createDraft(body);
        long docId = ((Number) draft.get("documentId")).longValue();

        BusinessException bad = assertThrows(BusinessException.class, () -> documents.execute(docId));
        assertEquals(409, bad.getCode(), "草稿不可直接执行，必须先提交与审核");

        documents.transition(docId, 1, "submit");
        documents.transition(docId, 2, "audit");
        Map<String, Object> executed = documents.execute(docId);
        assertEquals(3, ((Number) executed.get("toStatus")).intValue());
        assertEquals(12L, ((Number) inventory.query(10L, 1L).get(0).get("qty")).longValue());
        assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM system.audit_log WHERE document_id = ? AND action = 'stock_change'", Integer.class, docId));
    }
}
