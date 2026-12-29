package com.wms.mcp;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.wms.document.DocumentService;
import com.wms.procurement.ProcurementService;
import com.wms.production.ProductionService;
import com.wms.security.RequestContext;
import com.wms.warehouse.InventoryService;
import java.util.List;
import java.util.Map;
import org.springframework.ai.tool.annotation.Tool;
import org.springframework.ai.tool.annotation.ToolParam;
import org.springframework.stereotype.Service;

/**
 * SpringBoot 业务能力 MCP Server 工具集（阶段 3 仓储域，阶段 4 扩展采购/生产）。
 *
 * 安全边界：每个工具都显式执行 RequestContext.require()，未认证或角色不符一律拒绝；
 * MCP 只是协议，不能绕过 FastAPI 与 SpringBoot 双重权限校验。
 * AI 只可查询与创建 status=0 草稿，审核/执行/改库存不注册为 MCP 工具。
 */
@Service
public class McpTools {
    private final InventoryService inventory;
    private final DocumentService documents;
    private final ProcurementService procurement;
    private final ProductionService production;
    private final ObjectMapper mapper;

    public McpTools(InventoryService inventory, DocumentService documents,
                    ProcurementService procurement, ProductionService production, ObjectMapper mapper) {
        this.inventory = inventory;
        this.documents = documents;
        this.procurement = procurement;
        this.production = production;
        this.mapper = mapper;
    }

    private String json(Object value) {
        try {
            return mapper.writeValueAsString(value);
        } catch (Exception ex) {
            throw new IllegalStateException("JSON 序列化失败", ex);
        }
    }

    @Tool(description = "按商品与仓库查询唯一库存真相，返回现存量、冻结量与可用量")
    public String queryInventory(
            @ToolParam(description = "商品ID，可空表示全部") Long goodsId,
            @ToolParam(description = "仓库ID，可空表示全部") Long warehouseId) {
        RequestContext.require();
        return json(inventory.query(goodsId, warehouseId));
    }

    @Tool(description = "查询库存低于安全库存的商品清单，用于补货与采购建议")
    public String queryLowStock(@ToolParam(description = "仓库ID，可空") Long warehouseId) {
        RequestContext.require();
        List<Map<String, Object>> rows = inventory.query(null, warehouseId).stream()
                .filter(r -> Integer.valueOf(1).equals(r.get("lowStock")))
                .toList();
        return json(rows);
    }

    @Tool(description = "查询仓储单据列表与状态（只读）")
    public String queryStockDocuments(
            @ToolParam(description = "单据类型，可空") String documentType,
            @ToolParam(description = "状态码，可空") Integer status) {
        RequestContext.require();
        return json(documents.list(documentType, status));
    }

    @Tool(description = "管理员创建 status=0 入库草稿；不直接改动库存，需人工审核执行")
    public String createStockInDraft(
            @ToolParam(description = "仓库ID") Long warehouseId,
            @ToolParam(description = "商品ID") Long goodsId,
            @ToolParam(description = "数量") Long qty,
            @ToolParam(description = "库位ID") Long locationId,
            @ToolParam(description = "幂等键") String requestId) {
        RequestContext.requireRole("admin");
        return json(documents.createDraft(new DocumentService.CreateDraftBody(
                "stock_in", 0, null, warehouseId,
                List.of(new DocumentService.DraftItem(goodsId, qty, locationId, "", null)),
                requestId, "AI 经 MCP 创建入库草稿")));
    }

    @Tool(description = "基于低库存生成采购补货建议（只读，含建议采购量）")
    public String suggestPurchase(@ToolParam(description = "商品ID，可空") Long goodsId) {
        RequestContext.require();
        return json(procurement.suggestPurchase(goodsId));
    }

    @Tool(description = "查询采购订单列表与状态（只读）")
    public String queryPurchaseOrders(@ToolParam(description = "状态码，可空") Integer status) {
        RequestContext.require();
        return json(procurement.listOrders(status));
    }

    @Tool(description = "查询生产工单列表与状态（只读）")
    public String queryProductionOrders(@ToolParam(description = "状态码，可空") Integer status) {
        RequestContext.require();
        return json(production.listOrders(status));
    }

    @Tool(description = "查询产能建议（只读，评估对新生产计划的影响）")
    public String queryCapacityAdvice(@ToolParam(description = "成品ID，可空") Long productGoodsId) {
        RequestContext.require();
        return json(production.capacityAdvice(productGoodsId));
    }

    @Tool(description = "管理员创建 status=0 采购订单草稿；不直接改库存，需人工审核")
    public String createPurchaseOrderDraft(
            @ToolParam(description = "供应商ID") Long supplierId,
            @ToolParam(description = "商品ID") Long goodsId,
            @ToolParam(description = "数量") Long qty,
            @ToolParam(description = "仓库ID") Long warehouseId,
            @ToolParam(description = "幂等键") String requestKey) {
        RequestContext.requireRole("admin");
        return json(procurement.createOrder(new ProcurementService.OrderBody(
                supplierId, null, goodsId, qty, null, warehouseId, requestKey)));
    }

    @Tool(description = "管理员创建 status=0 生产工单草稿；领料与完工入库需仓储审核后执行")
    public String createProductionOrderDraft(
            @ToolParam(description = "成品ID") Long productGoodsId,
            @ToolParam(description = "数量") Long qty,
            @ToolParam(description = "入库仓库ID") Long warehouseId,
            @ToolParam(description = "幂等键") String requestKey) {
        RequestContext.requireRole("admin");
        return json(production.createOrder(new ProductionService.OrderBody(
                null, productGoodsId, qty, warehouseId, requestKey)));
    }
}
