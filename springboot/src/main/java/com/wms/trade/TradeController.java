package com.wms.trade;

import com.wms.common.ApiResponse;
import com.wms.common.BusinessException;
import com.wms.security.RequestContext;
import java.math.BigDecimal;
import java.sql.PreparedStatement;
import java.time.LocalDate;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.support.GeneratedKeyHolder;
import org.springframework.jdbc.support.KeyHolder;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

/**
 * /trade/** 企微端 AI 自动化业务域（PostgreSQL 业务真相源）：
 * CRM 客户档案、供应商报价与比价、销售订单、应收应付、挂账核销与对账单。
 * 库存数量仍只由 warehouse.inventory 维护，本控制器不直接改写库存。
 */
@RestController
@RequestMapping("/trade")
public class TradeController {
    private static final DateTimeFormatter DAY = DateTimeFormatter.ofPattern("yyyyMMdd");
    private final JdbcTemplate jdbc;

    public TradeController(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    private String nextNo(String table, String column, String prefix) {
        String day = LocalDate.now().format(DAY);
        String max = jdbc.queryForObject(
                "SELECT MAX(" + column + ") FROM " + table + " WHERE " + column + " LIKE ?",
                String.class, prefix + day + "%");
        int seq = (max == null || max.length() < 4) ? 1 : Integer.parseInt(max.substring(max.length() - 4)) + 1;
        return prefix + day + String.format("%04d", seq);
    }

    public record CrmBody(String customerName, String customerCode, String industry, String level,
                          BigDecimal creditLimit, Integer settlementDays, String owner, String contact,
                          String phone, String address) {}

    @GetMapping("/crm/customers")
    public ApiResponse<?> customers() {
        RequestContext.require();
        return ApiResponse.ok(jdbc.queryForList("""
                SELECT c.customer_id, c.customer_name, c.contact, c.phone, c.address,
                       p.customer_code, p.industry, p.level, p.credit_limit,
                       p.settlement_days, p.owner, p.status
                FROM system.customer c LEFT JOIN system.crm_customer p ON c.customer_id = p.customer_id
                ORDER BY c.customer_id DESC
                """));
    }

    @PostMapping("/crm/customers")
    @Transactional
    public ApiResponse<Map<String, Object>> saveCustomer(@RequestBody CrmBody body) {
        RequestContext.requireRole("admin");
        if (body.customerName() == null || body.customerName().isBlank()
                || body.customerCode() == null || body.customerCode().isBlank()) {
            throw new BusinessException(400, "客户名称与编码必填");
        }
        Long id = jdbc.queryForObject("SELECT MAX(customer_id) FROM system.customer", Long.class);
        long customerId = (id == null ? 0 : id) + 1;
        jdbc.update("""
                INSERT INTO system.customer (customer_id, customer_name, contact, phone, address)
                VALUES (?, ?, ?, ?, ?)
                """, customerId, body.customerName(), body.contact(), body.phone(), body.address());
        jdbc.update("""
                INSERT INTO system.crm_customer
                    (customer_id, customer_code, industry, level, credit_limit, settlement_days, owner)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """, customerId, body.customerCode(), body.industry(),
                body.level() == null ? "C" : body.level(),
                body.creditLimit() == null ? BigDecimal.ZERO : body.creditLimit(),
                body.settlementDays() == null ? 0 : body.settlementDays(), body.owner());
        return ApiResponse.ok(Map.of("customerId", customerId, "customerCode", body.customerCode()));
    }

    public record QuoteBody(Long inquiryId, Long supplierId, Long goodsId, BigDecimal unitPrice,
                            Integer qty, Integer leadDays, String requestId) {}

    @PostMapping("/quotes")
    @Transactional
    public ApiResponse<Map<String, Object>> collectQuote(@RequestBody QuoteBody body) {
        RequestContext.requireRole("admin");
        if (body.inquiryId() == null || body.supplierId() == null || body.goodsId() == null
                || body.unitPrice() == null || body.unitPrice().compareTo(BigDecimal.ZERO) <= 0) {
            throw new BusinessException(400, "询价单、供应商、物料与有效单价必填");
        }
        String no = nextNo("procurement.supplier_quote", "request_id", "Q");
        jdbc.update("""
                INSERT INTO procurement.supplier_quote
                    (inquiry_id, supplier_id, goods_id, unit_price, qty, lead_days, request_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """, body.inquiryId(), body.supplierId(), body.goodsId(), body.unitPrice(),
                body.qty() == null ? 1 : body.qty(), body.leadDays() == null ? 0 : body.leadDays(),
                body.requestId() == null || body.requestId().isBlank() ? no : body.requestId());
        return ApiResponse.ok(Map.of("collected", true, "inquiryId", body.inquiryId()));
    }

    /** 按物料行实时比价：最低价优先，同价时交期短者优先。 */
    @GetMapping("/comparison")
    public ApiResponse<?> compare(@RequestParam long inquiryId) {
        RequestContext.require();
        List<Map<String, Object>> rows = jdbc.queryForList("""
                SELECT q.goods_id, q.supplier_id, q.unit_price, q.lead_days, s.supplier_name
                FROM procurement.supplier_quote q
                JOIN procurement.supplier s ON q.supplier_id = s.supplier_id
                WHERE q.inquiry_id = ?
                ORDER BY q.goods_id, q.unit_price, q.lead_days
                """, inquiryId);
        Map<Long, List<Map<String, Object>>> grouped = new LinkedHashMap<>();
        for (Map<String, Object> row : rows) {
            grouped.computeIfAbsent(((Number) row.get("goods_id")).longValue(), k -> new ArrayList<>()).add(row);
        }
        List<Map<String, Object>> result = new ArrayList<>();
        for (Map.Entry<Long, List<Map<String, Object>>> entry : grouped.entrySet()) {
            List<Map<String, Object>> quotes = entry.getValue();
            Map<String, Object> best = quotes.get(0);
            BigDecimal low = (BigDecimal) best.get("unit_price");
            BigDecimal high = (BigDecimal) quotes.get(quotes.size() - 1).get("unit_price");
            Map<String, Object> item = new HashMap<>();
            item.put("goodsId", entry.getKey());
            item.put("recommendedSupplierId", best.get("supplier_id"));
            item.put("recommendedSupplierName", best.get("supplier_name"));
            item.put("recommendedPrice", low);
            item.put("lowestPrice", low);
            item.put("highestPrice", high);
            item.put("priceSpread", high.subtract(low));
            item.put("quoteCount", quotes.size());
            result.add(item);
        }
        return ApiResponse.ok(result);
    }

    public record SalesOrderBody(Long customerId, Long warehouseId, BigDecimal amount,
                                 Integer creditDays, String remark) {}

    @PostMapping("/sales-orders")
    @Transactional
    public ApiResponse<Map<String, Object>> createSalesOrder(@RequestBody SalesOrderBody body) {
        RequestContext.requireRole("admin");
        if (body.customerId() == null || body.warehouseId() == null
                || body.amount() == null || body.amount().compareTo(BigDecimal.ZERO) <= 0) {
            throw new BusinessException(400, "客户、仓库与有效订单金额必填");
        }
        String soNo = nextNo("warehouse.sales_order", "sales_order_no", "XS");
        KeyHolder key = new GeneratedKeyHolder();
        jdbc.update(conn -> {
            PreparedStatement ps = conn.prepareStatement(
                    "INSERT INTO warehouse.sales_order (sales_order_no, customer_id, warehouse_id, total_amount, status) "
                            + "VALUES (?, ?, ?, ?, 1)", new String[] {"sales_order_id"});
            ps.setString(1, soNo);
            ps.setLong(2, body.customerId());
            ps.setLong(3, body.warehouseId());
            ps.setBigDecimal(4, body.amount());
            return ps;
        }, key);
        if (key.getKey() == null) {
            throw new BusinessException(500, "销售订单主键生成失败");
        }
        long soId = key.getKey().longValue();
        String arNo = nextNo("system.receivable", "ar_no", "YS");
        jdbc.update("""
                INSERT INTO system.receivable
                    (ar_no, customer_id, source_type, source_id, source_no, amount, due_date)
                VALUES (?, ?, 'sales_order', ?, ?, ?, ?)
                """, arNo, body.customerId(), soId, soNo, body.amount(),
                LocalDate.now().plusDays(body.creditDays() == null ? 15 : body.creditDays()));
        return ApiResponse.ok(Map.of("salesOrderId", soId, "salesOrderNo", soNo, "receivableNo", arNo));
    }

    @GetMapping("/finance/bills")
    public ApiResponse<?> bills(@RequestParam(defaultValue = "receivable") String side) {
        RequestContext.require();
        if ("receivable".equals(side)) {
            return ApiResponse.ok(jdbc.queryForList("""
                    SELECT ar_id, ar_no, customer_id, amount, settled_amount,
                           (amount - settled_amount) AS balance, due_date, status
                    FROM system.receivable ORDER BY ar_id DESC
                    """));
        }
        if ("payable".equals(side)) {
            return ApiResponse.ok(jdbc.queryForList("""
                    SELECT ap_id, ap_no, supplier_id, amount, settled_amount,
                           (amount - settled_amount) AS balance, due_date, status
                    FROM system.payable ORDER BY ap_id DESC
                    """));
        }
        throw new BusinessException(400, "side 仅支持 receivable 或 payable");
    }

    public record SettleBody(String side, Long billId, BigDecimal amount, String method, String referenceNo) {}

    @PostMapping("/finance/settle")
    @Transactional
    public ApiResponse<Map<String, Object>> settle(@RequestBody SettleBody body) {
        RequestContext.requireRole("admin");
        if (body.billId() == null || body.amount() == null || body.amount().compareTo(BigDecimal.ZERO) <= 0) {
            throw new BusinessException(400, "单据与有效核销金额必填");
        }
        boolean ar = "receivable".equals(body.side());
        boolean ap = "payable".equals(body.side());
        if (!ar && !ap) {
            throw new BusinessException(400, "side 仅支持 receivable 或 payable");
        }
        String table = ar ? "system.receivable" : "system.payable";
        String idCol = ar ? "ar_id" : "ap_id";
        List<Map<String, Object>> rows = jdbc.queryForList(
                "SELECT amount, settled_amount FROM " + table + " WHERE " + idCol + " = ?", body.billId());
        if (rows.isEmpty()) {
            throw new BusinessException(400, "应收/应付单不存在");
        }
        BigDecimal amount = (BigDecimal) rows.get(0).get("amount");
        BigDecimal settled = (BigDecimal) rows.get(0).get("settled_amount");
        BigDecimal remaining = amount.subtract(settled);
        if (body.amount().compareTo(remaining) > 0) {
            throw new BusinessException(400, "核销金额超过未核销余额 " + remaining);
        }
        BigDecimal nextSettled = settled.add(body.amount());
        int status = nextSettled.compareTo(amount) >= 0 ? 2 : 1;
        jdbc.update("UPDATE " + table + " SET settled_amount = ?, status = ? WHERE " + idCol + " = ?",
                nextSettled, status, body.billId());
        String settleNo = nextNo("system.settlement_record", "settle_no", "JS");
        jdbc.update("""
                INSERT INTO system.settlement_record
                    (settle_no, side, bill_id, amount, method, reference_no, create_by)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """, settleNo, body.side(), body.billId(), body.amount(),
                body.method() == null ? "transfer" : body.method(), body.referenceNo(),
                RequestContext.require().username());
        return ApiResponse.ok(Map.of("settleNo", settleNo, "status", status));
    }

    public record StatementBody(String side, Long partnerId, LocalDate periodStart, LocalDate periodEnd) {}

    @PostMapping("/finance/statement")
    @Transactional
    public ApiResponse<Map<String, Object>> statement(@RequestBody StatementBody body) {
        RequestContext.requireRole("admin");
        if (body.partnerId() == null || body.periodStart() == null || body.periodEnd() == null
                || body.periodStart().isAfter(body.periodEnd())) {
            throw new BusinessException(400, "往来对象与有效期间必填");
        }
        boolean ar = "receivable".equals(body.side());
        String table = ar ? "system.receivable" : "system.payable";
        String partner = ar ? "customer_id" : "supplier_id";
        Map<String, Object> sum = jdbc.queryForMap("""
                SELECT COALESCE(SUM(amount), 0) AS total, COALESCE(SUM(settled_amount), 0) AS settled
                FROM """ + " " + table + " WHERE " + partner + " = ? AND CAST(create_time AS DATE) BETWEEN ? AND ?",
                body.partnerId(), body.periodStart(), body.periodEnd());
        BigDecimal total = (BigDecimal) sum.get("total");
        BigDecimal settled = (BigDecimal) sum.get("settled");
        String no = nextNo("system.account_statement", "statement_no", "DZ");
        jdbc.update("""
                INSERT INTO system.account_statement
                    (statement_no, side, partner_id, period_start, period_end,
                     total_amount, settled_amount, balance, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
                """, no, body.side(), body.partnerId(), body.periodStart(), body.periodEnd(),
                total, settled, total.subtract(settled));
        return ApiResponse.ok(Map.of("statementNo", no, "totalAmount", total,
                "settledAmount", settled, "balance", total.subtract(settled)));
    }
}
