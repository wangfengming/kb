package cn.kb.common;

import java.util.List;
import java.util.Map;
import org.springframework.http.ResponseEntity;
import org.springframework.http.converter.HttpMessageNotReadableException;
import org.springframework.web.HttpRequestMethodNotSupportedException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.multipart.MaxUploadSizeExceededException;
import org.springframework.web.multipart.MultipartException;
import org.springframework.web.multipart.support.MissingServletRequestPartException;
import org.springframework.web.servlet.resource.NoResourceFoundException;

@RestControllerAdvice
public class ErrorAdvice {
    @ExceptionHandler(HttpError.class)
    ResponseEntity<?> domain(HttpError error) {
        return ResponseEntity.status(error.status()).body(Map.of("detail", error.detail()));
    }

    @ExceptionHandler(MaxUploadSizeExceededException.class)
    ResponseEntity<?> maxUpload() {
        return domain(new HttpError(413, "文件超过 100 MB"));
    }

    @ExceptionHandler(MultipartException.class)
    ResponseEntity<?> invalidMultipart() {
        return domain(Inputs.missing("body", "file"));
    }

    @ExceptionHandler(MissingServletRequestPartException.class)
    ResponseEntity<?> missingPart(MissingServletRequestPartException error) {
        return domain(Inputs.missing("body", error.getRequestPartName()));
    }

    @ExceptionHandler(HttpMessageNotReadableException.class)
    ResponseEntity<?> invalidBody(HttpMessageNotReadableException error) {
        if (error.getCause() == null) {
            return domain(Inputs.missing("body"));
        }
        return domain(new HttpError(List.of(Map.of("type", "json_invalid", "loc", List.of("body"),
            "msg", "JSON decode error"))));
    }

    @ExceptionHandler(HttpRequestMethodNotSupportedException.class)
    ResponseEntity<?> methodNotAllowed(HttpRequestMethodNotSupportedException error) {
        return domain(new HttpError(405, "Method Not Allowed"));
    }

    @ExceptionHandler(NoResourceFoundException.class)
    ResponseEntity<?> endpointNotFound(NoResourceFoundException error) {
        return domain(new HttpError(404, "Not Found"));
    }
}
