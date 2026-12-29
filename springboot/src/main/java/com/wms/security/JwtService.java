package com.wms.security;

import io.jsonwebtoken.Claims;
import io.jsonwebtoken.Jwts;
import io.jsonwebtoken.security.Keys;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.Date;
import java.util.Map;
import javax.crypto.SecretKey;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

/**
 * 与 FastAPI core/security.py 共享 HS256 密钥与 claim 口径的双后端统一 JWT 服务。
 * 身份只从服务端验签结果中提取，不接受请求体或 MCP 参数注入。
 */
@Service
public class JwtService {
    private final SecretKey key;
    private final long expireMinutes;

    public JwtService(
            @Value("${wms.security.token-secret}") String secret,
            @Value("${wms.security.token-expire-minutes:720}") long expireMinutes) {
        byte[] raw = secret.getBytes(StandardCharsets.UTF_8);
        if (raw.length < 32) {
            throw new IllegalStateException("WMS_TOKEN_SECRET 至少 32 字节才能用于 HS256");
        }
        this.key = Keys.hmacShaKeyFor(raw);
        this.expireMinutes = expireMinutes;
    }

    public String issue(long userId, String username, String role) {
        long nowMs = System.currentTimeMillis();
        long expireMs = nowMs + expireMinutes * 60_000L;
        return Jwts.builder()
                .claim("userId", userId)
                .claim("role", role)
                .claim("loginTime", nowMs)
                .claim("expireTime", expireMs)
                .issuedAt(Date.from(Instant.ofEpochMilli(nowMs)))
                .expiration(Date.from(Instant.ofEpochMilli(expireMs)))
                .claim("user", Map.of("userId", userId, "userName", username, "roleName", role))
                .signWith(key)
                .compact();
    }

    public Claims verify(String token) {
        return Jwts.parser().verifyWith(key).build().parseSignedClaims(token).getPayload();
    }

    public RequestContext.Actor parse(String token) {
        Claims claims = verify(token);
        Object uid = claims.get("userId");
        if (uid == null) {
            throw new com.wms.common.BusinessException(401, "令牌缺少用户身份");
        }
        long userId = uid instanceof Number n ? n.longValue() : Long.parseLong(String.valueOf(uid));
        String role = String.valueOf(claims.getOrDefault("role", "user"));
        String username = role;
        if (claims.get("user") instanceof Map<?, ?> user && user.get("userName") != null) {
            username = String.valueOf(user.get("userName"));
        }
        return new RequestContext.Actor(userId, username, role);
    }
}
