package com.wms.security;

/** 请求级身份透传（ThreadLocal），等价于 FastAPI 的 ContextVar，禁止由请求体注入。 */
public final class RequestContext {
    private static final ThreadLocal<Actor> CURRENT = new ThreadLocal<>();

    private RequestContext() {}

    public record Actor(long userId, String username, String role) {}

    public static void set(Actor actor) {
        CURRENT.set(actor);
    }

    public static Actor get() {
        return CURRENT.get();
    }

    /** 要求已认证身份，未认证默认拒绝。 */
    public static Actor require() {
        Actor actor = CURRENT.get();
        if (actor == null) {
            throw new com.wms.common.BusinessException(401, "未登录或令牌已失效");
        }
        return actor;
    }

    public static Actor requireRole(String... roles) {
        Actor actor = require();
        for (String role : roles) {
            if (role.equals(actor.role())) {
                return actor;
            }
        }
        throw new com.wms.common.BusinessException(403, "当前角色无权执行该操作");
    }

    public static void clear() {
        CURRENT.remove();
    }
}
