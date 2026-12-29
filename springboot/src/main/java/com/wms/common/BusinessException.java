package com.wms.common;

/** 业务异常：携带与 shared/errors/codes.json 对齐的错误码。 */
public class BusinessException extends RuntimeException {
    private final int code;

    public BusinessException(int code, String message) {
        super(message);
        this.code = code;
    }

    public int getCode() {
        return code;
    }
}
