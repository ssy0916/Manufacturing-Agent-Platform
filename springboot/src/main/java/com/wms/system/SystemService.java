package com.wms.system;

import com.wms.common.ApiResponse;
import com.wms.common.BusinessException;
import com.wms.security.JwtService;
import java.util.List;
import java.util.Map;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.stereotype.Service;

/** 统一认证与用户/角色查询：bcrypt 哈希与 FastAPI 兼容。 */
@Service
public class SystemService {
    private final JdbcTemplate jdbc;
    private final JwtService jwtService;
    private final BCryptPasswordEncoder encoder = new BCryptPasswordEncoder();

    public SystemService(JdbcTemplate jdbc, JwtService jwtService) {
        this.jdbc = jdbc;
        this.jwtService = jwtService;
    }

    public Map<String, Object> login(String username, String password) {
        List<Map<String, Object>> rows = jdbc.queryForList(
                "SELECT user_id, user_name, password_hash, role_name, status FROM system.sys_user WHERE user_name = ?",
                username);
        if (rows.isEmpty()) {
            throw new BusinessException(401, "用户名或密码错误");
        }
        Map<String, Object> row = rows.get(0);
        if (!Integer.valueOf(1).equals(row.get("status")) || !encoder.matches(password, String.valueOf(row.get("password_hash")))) {
            throw new BusinessException(401, "用户名或密码错误");
        }
        long userId = ((Number) row.get("user_id")).longValue();
        String role = String.valueOf(row.get("role_name"));
        String token = jwtService.issue(userId, username, role);
        return Map.of("token", token, "userId", userId, "userName", username, "role", role);
    }

    public List<Map<String, Object>> listUsers() {
        return jdbc.queryForList(
                "SELECT user_id AS userId, user_name AS userName, role_name AS roleName, status FROM system.sys_user ORDER BY user_id");
    }

    public List<Map<String, Object>> listPermissions(String role) {
        return jdbc.queryForList(
                "SELECT domain, capability, risk_level AS riskLevel FROM system.sys_permission WHERE role_name = ? ORDER BY capability",
                role);
    }

    public Map<String, Object> createUser(String username, String password, String role) {
        if (username == null || username.isBlank() || password == null || password.length() < 6) {
            throw new BusinessException(400, "用户名不能为空且密码至少 6 位");
        }
        try {
            jdbc.update(
                    "INSERT INTO system.sys_user (user_name, password_hash, role_name) VALUES (?, ?, ?)",
                    username, encoder.encode(password), role == null ? "user" : role);
        } catch (org.springframework.dao.DuplicateKeyException ex) {
            throw new BusinessException(409, "用户名已存在");
        }
        return Map.of("userName", username, "role", role == null ? "user" : role);
    }
}
