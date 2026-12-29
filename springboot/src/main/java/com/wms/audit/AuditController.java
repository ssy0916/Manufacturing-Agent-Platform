package com.wms.audit;

import com.wms.common.ApiResponse;
import com.wms.security.RequestContext;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

/** 审计轨迹查询（管理员）。 */
@RestController
@RequestMapping("/audit")
public class AuditController {
    private final AuditService service;

    public AuditController(AuditService service) {
        this.service = service;
    }

    @GetMapping("/logs")
    public ApiResponse<?> logs(@RequestParam(required = false) String documentType,
                               @RequestParam(required = false) Long documentId,
                               @RequestParam(defaultValue = "50") int limit) {
        RequestContext.requireRole("admin");
        return ApiResponse.ok(service.query(documentType, documentId, limit));
    }
}
