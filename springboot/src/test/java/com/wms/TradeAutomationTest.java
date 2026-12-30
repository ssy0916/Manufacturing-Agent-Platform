package com.wms;

import static org.junit.jupiter.api.Assertions.*;

import com.wms.security.RequestContext;
import com.wms.trade.TradeController;
import java.math.BigDecimal;
import java.time.LocalDate;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.ActiveProfiles;

/** 企微端 AI 自动化业务域（PostgreSQL/H2）：CRM、报价比价、销售订单、应收核销与对账。 */
@SpringBootTest
@ActiveProfiles("test")
class TradeAutomationTest {
    @Autowired TradeController trade;
    @Autowired JdbcTemplate jdbc;

    @BeforeEach
    void setUp() {
        RequestContext.set(new RequestContext.Actor(1L, "admin", "admin"));
        jdbc.update("DELETE FROM system.account_statement");
        jdbc.update("DELETE FROM system.settlement_record");
        jdbc.update("DELETE FROM system.receivable");
        jdbc.update("DELETE FROM system.payable");
        jdbc.update("DELETE FROM warehouse.sales_order_item");
        jdbc.update("DELETE FROM warehouse.sales_order");
        jdbc.update("DELETE FROM procurement.comparison_result");
        jdbc.update("DELETE FROM procurement.supplier_quote");
        jdbc.update("DELETE FROM system.crm_contact");
        jdbc.update("DELETE FROM system.crm_customer");
        jdbc.update("DELETE FROM system.customer");
        jdbc.update("DELETE FROM system.inquiry_order");
        jdbc.update("MERGE INTO procurement.supplier (supplier_id, supplier_name, supplier_code) KEY(supplier_id) VALUES (1, '供应商A', 'S1')");
        jdbc.update("MERGE INTO procurement.supplier (supplier_id, supplier_name, supplier_code) KEY(supplier_id) VALUES (2, '供应商B', 'S2')");
        jdbc.update("MERGE INTO warehouse.goods (goods_id, goods_name, goods_code, safety_stock) KEY(goods_id) VALUES (10, '轴承6204', 'G10', 5)");
        jdbc.update("MERGE INTO warehouse.warehouse (warehouse_id, warehouse_name, warehouse_code) KEY(warehouse_id) VALUES (1, '主仓', 'WH01')");
    }

    @AfterEach
    void tearDown() {
        RequestContext.clear();
    }

    @Test
    void crmQuoteComparisonSalesOrderSettlementAndStatement() {
        Map<String, Object> crm = trade.saveCustomer(new TradeController.CrmBody(
                " MRO 工业客户", "CRM1001", "MRO 工业品", "A",
                new BigDecimal("100000"), 15, "admin", "张工", "13800000000", "成都")).data();
        assertNotNull(crm.get("customerId"));
        assertEquals(1, ((List<?>) trade.customers().data()).size());

        long inquiryId = 901L;
        trade.collectQuote(new TradeController.QuoteBody(inquiryId, 1L, 10L, new BigDecimal("65.00"), 20, 3, "q-1"));
        trade.collectQuote(new TradeController.QuoteBody(inquiryId, 2L, 10L, new BigDecimal("62.50"), 20, 5, "q-2"));
        List<?> compared = (List<?>) trade.compare(inquiryId).data();
        assertEquals(1, compared.size());
        @SuppressWarnings("unchecked")
        Map<String, Object> best = (Map<String, Object>) compared.get(0);
        assertEquals(2L, ((Number) best.get("recommendedSupplierId")).longValue());
        assertEquals(0, new BigDecimal("2.50").compareTo((BigDecimal) best.get("priceSpread")));

        Map<String, Object> so = trade.createSalesOrder(new TradeController.SalesOrderBody(
                ((Number) crm.get("customerId")).longValue(), 1L, new BigDecimal("1250.00"), 15, "自动转单")).data();
        assertNotNull(so.get("salesOrderNo"));
        assertNotNull(so.get("receivableNo"));
        List<?> bills = (List<?>) trade.bills("receivable").data();
        assertEquals(1, bills.size());
        @SuppressWarnings("unchecked")
        Map<String, Object> ar = (Map<String, Object>) bills.get(0);
        long arId = ((Number) ar.get("ar_id")).longValue();

        assertThrows(com.wms.common.BusinessException.class, () -> trade.settle(
                new TradeController.SettleBody("receivable", arId, new BigDecimal("2000"), "transfer", null)));
        Map<String, Object> settled = trade.settle(
                new TradeController.SettleBody("receivable", arId, new BigDecimal("500"), "wecom", "WX-1")).data();
        assertEquals(1, ((Number) settled.get("status")).intValue());
        Map<String, Object> statement = trade.statement(new TradeController.StatementBody(
                "receivable", ((Number) crm.get("customerId")).longValue(),
                LocalDate.now().minusDays(1), LocalDate.now().plusDays(1))).data();
        assertEquals(0, new BigDecimal("750.00").compareTo((BigDecimal) statement.get("balance")));
    }
}
