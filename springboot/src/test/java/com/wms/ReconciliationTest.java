package com.wms;

import static org.junit.jupiter.api.Assertions.*;

import com.wms.common.BusinessException;
import com.wms.security.RequestContext;
import com.wms.warehouse.ReconciliationService;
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

/** 旧库幂等迁移与一致性快照验收。 */
@SpringBootTest
@ActiveProfiles("test")
class ReconciliationTest {
    @Autowired ReconciliationService reconciliation;
    @Autowired JdbcTemplate jdbc;

    @BeforeEach
    void setUp() {
        RequestContext.set(new RequestContext.Actor(1L, "admin", "admin"));
        jdbc.update("DELETE FROM warehouse.inventory_ledger");
        jdbc.update("DELETE FROM warehouse.stock_document_item");
        jdbc.update("DELETE FROM warehouse.stock_document");
        jdbc.update("DELETE FROM warehouse.inventory");
        jdbc.update("DELETE FROM system.audit_log");
        jdbc.update("DELETE FROM warehouse.location WHERE location_id = 200");
        jdbc.update("DELETE FROM warehouse.area WHERE area_id = 2");
        jdbc.update("DELETE FROM warehouse.goods WHERE goods_id = 99");
        jdbc.update("DELETE FROM warehouse.warehouse WHERE warehouse_id = 2");
    }

    @AfterEach
    void tearDown() {
        RequestContext.clear();
    }

    private ReconciliationService.ImportBody sample() {
        return new ReconciliationService.ImportBody(
                List.of(new ReconciliationService.LegacyWarehouse(2L, "WH-MIG", "迁移仓")),
                List.of(new ReconciliationService.LegacyArea(2L, 2L, "A-MIG", "迁移区")),
                List.of(new ReconciliationService.LegacyLocation(200L, 2L, "M-01")),
                List.of(new ReconciliationService.LegacyGoods(99L, "G99", "迁移物料", "件", 3)),
                List.of(new ReconciliationService.LegacyInventory(2L, 99L, 200L, "", 25L, 5L)),
                List.of(new ReconciliationService.LegacyLedger("mig-" + UUID.randomUUID(), 1L,
                        "migration", 1L, "IN-MIG", 2L, 99L, 200L, "", 25L, 0L, 25L, "旧库迁移")),
                List.of(new ReconciliationService.LegacyDocument("IN-MIG", "stock_in", 1, 1L,
                        2L, 25L, 3, "migration", "doc-mig", "旧库单据"))
        );
    }

    @Test
    void importIsIdempotentAndSnapshotReflectsTruth() {
        ReconciliationService.ImportBody body = sample();
        Map<String, Object> first = reconciliation.importLegacy(body);
        @SuppressWarnings("unchecked")
        Map<String, Integer> inserted = (Map<String, Integer>) first.get("inserted");
        assertTrue(inserted.get("warehouses") >= 1);
        assertTrue(inserted.get("inventory") >= 1);
        assertTrue(inserted.get("ledger") >= 1);
        assertTrue(inserted.get("documents") >= 1);

        Map<String, Object> snapshot = reconciliation.snapshot();
        @SuppressWarnings("unchecked")
        Map<String, Object> ledger = (Map<String, Object>) snapshot.get("ledger");
        assertTrue(((Number) ledger.get("count")).longValue() >= 1);
        assertTrue(((Number) ledger.get("sumDelta")).longValue() >= 25L);

        Map<String, Object> second = reconciliation.importLegacy(body);
        @SuppressWarnings("unchecked")
        Map<String, Integer> secondInserted = (Map<String, Integer>) second.get("inserted");
        assertEquals(0, secondInserted.get("warehouses"));
        assertEquals(0, secondInserted.get("inventory"));
        assertEquals(0, secondInserted.get("ledger"));
        assertEquals(0, secondInserted.get("documents"));
    }

    @Test
    void importNeverOverwritesLiveInventoryTruth() {
        reconciliation.importLegacy(sample());
        jdbc.update("UPDATE warehouse.inventory SET qty = 999 WHERE warehouse_id = 2 AND goods_id = 99");
        reconciliation.importLegacy(sample());
        Integer qty = jdbc.queryForObject(
                "SELECT qty FROM warehouse.inventory WHERE warehouse_id = 2 AND goods_id = 99", Integer.class);
        assertEquals(999, qty, "PG 已是运行真相，重复导入不得覆盖库存");
    }

    @Test
    void rejectsNonConservingLedgerAndNonAdmin() {
        ReconciliationService.ImportBody bad = new ReconciliationService.ImportBody(
                List.of(), List.of(), List.of(), List.of(), List.of(),
                List.of(new ReconciliationService.LegacyLedger("bad-" + UUID.randomUUID(), 1L,
                        "migration", 1L, "BAD", 1L, 10L, 100L, "", 10L, 0L, 99L, "非法")),
                List.of());
        assertThrows(BusinessException.class, () -> reconciliation.importLegacy(bad));

        RequestContext.set(new RequestContext.Actor(2L, "user", "user"));
        assertThrows(BusinessException.class, () -> reconciliation.snapshot());
        assertThrows(BusinessException.class, () -> reconciliation.importLegacy(sample()));
    }
}
