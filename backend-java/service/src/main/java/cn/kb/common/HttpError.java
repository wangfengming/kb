package cn.kb.common;

public class HttpError extends RuntimeException {
    private final int status;
    private final Object detail;

    public HttpError(int status, String message) {
        super(message);
        this.status = status;
        this.detail = message;
    }

    public HttpError(Object detail) {
        super("请求字段校验失败");
        this.status = 422;
        this.detail = detail;
    }

    public int status() {
        return status;
    }

    public Object detail() {
        return detail;
    }
}
