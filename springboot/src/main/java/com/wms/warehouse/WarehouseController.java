package com.wms.warehouse;

import com.wms.common.ApiResponse;
import com.wms.document.DocumentService;
import com.wms.security.RequestContext;
import java.util.List;
import java.util.Map;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

/** /warehouse/** 仓储域：唯一库存查询、库存原子变动、冻结与单据引擎。 */
@RestController
@RequestMapping("/warehouse")
public class WarehouseController {
    private final InventoryService inventory;
    private final DocumentService documents;
    private final ReconciliationService reconciliation;
    private final JdbcTemplate jdbc;

    public WarehouseController(InventoryService inventory, DocumentService documents,
                               ReconciliationService reconciliation, JdbcTemplate jdbc) {
        this.inventory = inventory;
        this.documents = documents;
        this.reconciliation = reconciliation;
        this.jdbc = jdbc;
    }

    @GetMapping("/inventory")
    public ApiResponse<?> queryInventory(@RequestParam(required = false) Long goodsId,
                                         @RequestParam(required = false) Long warehouseId) {
        RequestContext.require();
        return ApiResponse.ok(inventory.query(goodsId, warehouseId));
    }

    @GetMapping("/inventory/ledger")
    public ApiResponse<?> ledger(@RequestParam(required = false) Long goodsId,
                                 @RequestParam(defaultValue = "50") int limit) {
        RequestContext.require();
        return ApiResponse.ok(inventory.ledger(goodsId, limit));
    }

    public record StockChangeBody(String requestId, String documentType, Long documentId, String documentNo,
                                  Long warehouseId, Long goodsId, Long locationId, String batchNo,
                                  long deltaQty, String reason) {}
    public record FreezeBody(Long warehouseId, Long goodsId, Long locationId, String batchNo,
                             long deltaQty, String requestId) {}

    @PostMapping("/inventory/change")
    public ApiResponse<Map<String, Object>> change(@RequestBody StockChangeBody body) {
        RequestContext.requireRole("admin");
        return ApiResponse.ok(inventory.apply(new InventoryService.StockChange(
                body.requestId(), body.documentType(), body.documentId(), body.documentNo(),
                body.warehouseId(), body.goodsId(), body.locationId(), body.batchNo(),
                body.deltaQty(), body.reason())));
    }

    @PostMapping("/inventory/freeze")
    public ApiResponse<Map<String, Object>> freeze(@RequestBody FreezeBody body) {
        RequestContext.requireRole("admin");
        return ApiResponse.ok(inventory.freeze(body.warehouseId(), body.goodsId(), body.locationId(),
                body.batchNo(), body.deltaQty(), body.requestId()));
    }

    @PostMapping("/documents/draft")
    public ApiResponse<Map<String, Object>> createDraft(@RequestBody DocumentService.CreateDraftBody body) {
        RequestContext.requireRole("admin");
        return ApiResponse.ok(documents.createDraft(body));
    }

    @PostMapping("/documents/{id}/submit")
    public ApiResponse<Map<String, Object>> submit(@PathVariable long id) {
        return ApiResponse.ok(documents.transition(id, 1, "submit"));
    }

    @PostMapping("/documents/{id}/audit")
    public ApiResponse<Map<String, Object>> audit(@PathVariable long id) {
        RequestContext.requireRole("admin");
        return ApiResponse.ok(documents.transition(id, 2, "audit"));
    }

    @PostMapping("/documents/{id}/execute")
    public ApiResponse<Map<String, Object>> execute(@PathVariable long id) {
        return ApiResponse.ok(documents.execute(id));
    }

    @PostMapping("/documents/{id}/cancel")
    public ApiResponse<Map<String, Object>> cancel(@PathVariable long id) {
        return ApiResponse.ok(documents.transition(id, 9, "cancel"));
    }

    @GetMapping("/documents")
    public ApiResponse<?> listDocuments(@RequestParam(required = false) String documentType,
                                        @RequestParam(required = false) Integer status) {
        RequestContext.require();
        return ApiResponse.ok(documents.list(documentType, status));
    }

    @GetMapping("/documents/{id}")
    public ApiResponse<?> documentDetail(@PathVariable long id) {
        RequestContext.require();
        return ApiResponse.ok(documents.detail(id));
    }

    @GetMapping("/warehouses")
    public ApiResponse<?> warehouses() {
        RequestContext.require();
        return ApiResponse.ok(jdbc.queryForList("""
                SELECT warehouse_id AS warehouseId, warehouse_name AS warehouseName,
                       warehouse_code AS warehouseCode, status FROM warehouse.warehouse ORDER BY warehouse_id
                """));
    }

    @GetMapping("/goods")
    public ApiResponse<?> goods() {
        RequestContext.require();
        return ApiResponse.ok(jdbc.queryForList("""
                SELECT goods_id AS goodsId, goods_name AS goodsName, goods_code AS goodsCode,
                       unit, safety_stock AS safetyStock FROM warehouse.goods ORDER BY goods_id
                """));
    }

    @GetMapping("/locations")
    public ApiResponse<?> locations(@RequestParam(required = false) Long warehouseId) {
        RequestContext.require();
        return ApiResponse.ok(jdbc.queryForList("""
                SELECT l.location_id AS locationId, l.location_code AS locationCode,
                       a.area_id AS areaId, a.warehouse_id AS warehouseId
                FROM warehouse.location l JOIN warehouse.area a ON l.area_id = a.area_id
                WHERE (? IS NULL OR a.warehouse_id = ?) ORDER BY l.location_id
                """, warehouseId, warehouseId));
    }

    /** PG 侧一致性核对快照（管理员），供 scripts/migrate_to_postgres.py 只读比对。 */
    @GetMapping("/reconcile")
    public ApiResponse<?> reconcile() {
        return ApiResponse.ok(reconciliation.snapshot());
    }

    /** 旧库 SQLite 幂等迁移导入（管理员，只补缺失不覆盖 PG 真相）。 */
    @PostMapping("/migrate/import")
    public ApiResponse<?> importLegacy(@RequestBody ReconciliationService.ImportBody body) {
        return ApiResponse.ok(reconciliation.importLegacy(body));
    }
}
