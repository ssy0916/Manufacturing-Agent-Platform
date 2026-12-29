package com.wms.procurement;

import com.wms.common.ApiResponse;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

/** /procurement/** 采购域接口：供应商、采购申请、订单、到货预约与评估。 */
@RestController
@RequestMapping("/procurement")
public class ProcurementController {
    private final ProcurementService service;

    public ProcurementController(ProcurementService service) {
        this.service = service;
    }

    @GetMapping("/suppliers")
    public ApiResponse<?> suppliers() { return ApiResponse.ok(service.listSuppliers()); }

    @PostMapping("/suppliers")
    public ApiResponse<?> createSupplier(@RequestBody ProcurementService.SupplierBody body) {
        return ApiResponse.ok(service.createSupplier(body));
    }

    @PostMapping("/evaluations")
    public ApiResponse<?> evaluate(@RequestBody ProcurementService.EvaluationBody body) {
        return ApiResponse.ok(service.evaluate(body));
    }

    @GetMapping("/evaluations")
    public ApiResponse<?> evaluations() { return ApiResponse.ok(service.listEvaluations()); }

    @GetMapping("/requests")
    public ApiResponse<?> requests(@RequestParam(required = false) Integer status) {
        return ApiResponse.ok(service.listRequests(status));
    }

    @PostMapping("/requests")
    public ApiResponse<?> createRequest(@RequestBody ProcurementService.RequestBody body) {
        return ApiResponse.ok(service.createRequest(body));
    }

    @PostMapping("/requests/{id}/submit")
    public ApiResponse<?> submitRequest(@PathVariable long id) { return ApiResponse.ok(service.transitionRequest(id, 1)); }

    @PostMapping("/requests/{id}/audit")
    public ApiResponse<?> auditRequest(@PathVariable long id) { return ApiResponse.ok(service.transitionRequest(id, 2)); }

    @GetMapping("/orders")
    public ApiResponse<?> orders(@RequestParam(required = false) Integer status) {
        return ApiResponse.ok(service.listOrders(status));
    }

    @PostMapping("/orders")
    public ApiResponse<?> createOrder(@RequestBody ProcurementService.OrderBody body) {
        return ApiResponse.ok(service.createOrder(body));
    }

    @PostMapping("/orders/{id}/submit")
    public ApiResponse<?> submitOrder(@PathVariable long id) { return ApiResponse.ok(service.transitionOrder(id, 1)); }

    @PostMapping("/orders/{id}/audit")
    public ApiResponse<?> auditOrder(@PathVariable long id) { return ApiResponse.ok(service.transitionOrder(id, 2)); }

    @PostMapping("/orders/{id}/ship")
    public ApiResponse<?> shipOrder(@PathVariable long id) { return ApiResponse.ok(service.transitionOrder(id, 3)); }

    @PostMapping("/orders/{id}/complete")
    public ApiResponse<?> completeOrder(@PathVariable long id) { return ApiResponse.ok(service.transitionOrder(id, 4)); }

    @GetMapping("/arrivals")
    public ApiResponse<?> arrivals() { return ApiResponse.ok(service.listArrivals()); }

    @PostMapping("/arrivals")
    public ApiResponse<?> createArrival(@RequestBody ProcurementService.ArrivalBody body) {
        return ApiResponse.ok(service.createArrival(body));
    }

    @PostMapping("/arrivals/{id}/receive")
    public ApiResponse<?> receiveArrival(@PathVariable long id, @RequestBody ProcurementService.ReceiveBody body) {
        return ApiResponse.ok(service.receiveArrival(id, body));
    }

    @GetMapping("/suggestions")
    public ApiResponse<?> suggestions(@RequestParam(required = false) Long goodsId) {
        return ApiResponse.ok(service.suggestPurchase(goodsId));
    }
}
