package com.wms.system;

import com.wms.common.ApiResponse;
import com.wms.security.RequestContext;
import java.util.Map;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

/** /system/** 统一认证与权限接口。 */
@RestController
@RequestMapping("/system")
public class SystemController {
    private final SystemService service;

    public SystemController(SystemService service) {
        this.service = service;
    }

    public record LoginBody(String username, String password) {}
    public record CreateUserBody(String username, String password, String role) {}

    @PostMapping("/login")
    public ApiResponse<Map<String, Object>> login(@RequestBody LoginBody body) {
        return ApiResponse.ok(service.login(body.username(), body.password()));
    }

    @GetMapping("/users")
    public ApiResponse<?> users() {
        RequestContext.requireRole("admin");
        return ApiResponse.ok(service.listUsers());
    }

    @PostMapping("/users")
    public ApiResponse<Map<String, Object>> createUser(@RequestBody CreateUserBody body) {
        RequestContext.requireRole("admin");
        return ApiResponse.ok(service.createUser(body.username(), body.password(), body.role()));
    }

    @GetMapping("/permissions")
    public ApiResponse<?> permissions(@RequestParam(defaultValue = "user") String role) {
        RequestContext.require();
        return ApiResponse.ok(service.listPermissions(role));
    }
}
