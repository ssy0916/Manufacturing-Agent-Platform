package com.wms.common;

/** 与 FastAPI core/response.py 对齐的统一响应体：{code, msg, data}。 */
public record ApiResponse<T>(int code, String msg, T data) {
    public static <T> ApiResponse<T> ok(T data) {
        return new ApiResponse<>(0, "ok", data);
    }

    public static ApiResponse<Void> ok(String msg) {
        return new ApiResponse<>(0, msg, null);
    }

    public static ApiResponse<Void> fail(int code, String msg) {
        return new ApiResponse<>(code, msg, null);
    }
}
