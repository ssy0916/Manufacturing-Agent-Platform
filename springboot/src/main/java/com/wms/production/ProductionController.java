package com.wms.production;

import com.wms.common.ApiResponse;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

/** /production/** 生产域接口：BOM、生产计划、工单、领料、完工入库与产能建议。 */
@RestController
@RequestMapping("/production")
public class ProductionController {
    private final ProductionService service;

    public ProductionController(ProductionService service) {
        this.service = service;
    }

    @GetMapping("/boms")
    public ApiResponse<?> boms(@RequestParam(required = false) Long productGoodsId) {
        return ApiResponse.ok(service.listBoms(productGoodsId));
    }

    @PostMapping("/boms")
    public ApiResponse<?> upsertBom(@RequestBody ProductionService.BomBody body) {
        return ApiResponse.ok(service.upsertBom(body));
    }

    @GetMapping("/boms/explode")
    public ApiResponse<?> explode(@RequestParam Long productGoodsId, @RequestParam(defaultValue = "1") long qty) {
        return ApiResponse.ok(service.explodeBom(productGoodsId, qty));
    }

    @GetMapping("/plans")
    public ApiResponse<?> plans(@RequestParam(required = false) Integer status) {
        return ApiResponse.ok(service.listPlans(status));
    }

    @PostMapping("/plans")
    public ApiResponse<?> createPlan(@RequestBody ProductionService.PlanBody body) {
        return ApiResponse.ok(service.createPlan(body));
    }

    @PostMapping("/plans/{id}/release")
    public ApiResponse<?> releasePlan(@PathVariable long id) { return ApiResponse.ok(service.transitionPlan(id, 1)); }

    @PostMapping("/plans/{id}/complete")
    public ApiResponse<?> completePlan(@PathVariable long id) { return ApiResponse.ok(service.transitionPlan(id, 2)); }

    @GetMapping("/orders")
    public ApiResponse<?> orders(@RequestParam(required = false) Integer status) {
        return ApiResponse.ok(service.listOrders(status));
    }

    @PostMapping("/orders")
    public ApiResponse<?> createOrder(@RequestBody ProductionService.OrderBody body) {
        return ApiResponse.ok(service.createOrder(body));
    }

    @PostMapping("/orders/{id}/release")
    public ApiResponse<?> releaseOrder(@PathVariable long id) { return ApiResponse.ok(service.transitionOrder(id, 1)); }

    @PostMapping("/orders/{id}/issue-start")
    public ApiResponse<?> issueStart(@PathVariable long id) { return ApiResponse.ok(service.transitionOrder(id, 2)); }

    @PostMapping("/orders/{id}/produce")
    public ApiResponse<?> produce(@PathVariable long id) { return ApiResponse.ok(service.transitionOrder(id, 3)); }

    @PostMapping("/orders/{id}/complete")
    public ApiResponse<?> completeOrder(@PathVariable long id) { return ApiResponse.ok(service.transitionOrder(id, 4)); }

    @PostMapping("/material-issues")
    public ApiResponse<?> createIssue(@RequestBody ProductionService.IssueBody body) {
        return ApiResponse.ok(service.createMaterialIssue(body));
    }

    @GetMapping("/material-issues")
    public ApiResponse<?> issues() { return ApiResponse.ok(service.listMaterialIssues()); }

    @PostMapping("/completions")
    public ApiResponse<?> createCompletion(@RequestBody ProductionService.CompletionBody body) {
        return ApiResponse.ok(service.createCompletion(body));
    }

    @GetMapping("/completions")
    public ApiResponse<?> completions() { return ApiResponse.ok(service.listCompletions()); }

    @GetMapping("/capacity-advice")
    public ApiResponse<?> capacityAdvice(@RequestParam(required = false) Long productGoodsId) {
        return ApiResponse.ok(service.capacityAdvice(productGoodsId));
    }
}
