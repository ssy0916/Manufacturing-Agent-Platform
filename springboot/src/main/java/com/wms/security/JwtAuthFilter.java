package com.wms.security;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.wms.common.ApiResponse;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

/** 认证过滤器：校验 Bearer JWT 并写入 RequestContext，未登记路径默认拒绝。 */
@Component
public class JwtAuthFilter extends OncePerRequestFilter {
    private final JwtService jwtService;
    private final ObjectMapper objectMapper;

    public JwtAuthFilter(JwtService jwtService, ObjectMapper objectMapper) {
        this.jwtService = jwtService;
        this.objectMapper = objectMapper;
    }

    @Override
    protected boolean shouldNotFilter(HttpServletRequest request) {
        String path = request.getServletPath();
        // MCP 只是工具协议，不是安全边界：/mcp 同样必须携带有效 Bearer JWT
        return path.equals("/system/login") || path.equals("/actuator/health");
    }

    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response,
                                    FilterChain chain) throws ServletException, IOException {
        String header = request.getHeader("Authorization");
        if (header == null || !header.startsWith("Bearer ")) {
            writeUnauthorized(response, "缺少 Authorization: Bearer 令牌");
            return;
        }
        try {
            RequestContext.Actor actor = jwtService.parse(header.substring(7).trim());
            RequestContext.set(actor);
            chain.doFilter(request, response);
        } catch (Exception ex) {
            writeUnauthorized(response, "令牌无效或已过期");
        } finally {
            RequestContext.clear();
        }
    }

    private void writeUnauthorized(HttpServletResponse response, String msg) throws IOException {
        response.setStatus(HttpServletResponse.SC_UNAUTHORIZED);
        response.setContentType(MediaType.APPLICATION_JSON_VALUE);
        response.setCharacterEncoding("UTF-8");
        objectMapper.writeValue(response.getWriter(), ApiResponse.fail(401, msg));
    }
}
