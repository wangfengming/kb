package cn.kb.common;

import com.fasterxml.jackson.databind.JsonNode;
import java.math.BigInteger;
import java.util.Arrays;
import java.util.List;
import java.util.Map;

public final class Inputs {
    private Inputs() {}

    public static void requireObject(JsonNode body) {
        if (body.isNull()) throw missing("body");
        if (!body.isObject()) throw bad(List.of("body"), body, "model_attributes_type",
            "Input should be a valid dictionary or object to extract fields from", null);
    }

    public static String text(JsonNode body, String name, String fallback, int min, int max) {
        return text(body, name, fallback, min, max, false);
    }

    public static String text(JsonNode body, String name, String fallback, int min, int max, boolean strip) {
        JsonNode value = body.get(name);
        if (value == null && fallback == null && min > 0) throw missing("body", name);
        if (value == null) return fallback;
        if (!value.isTextual()) {
            throw bad("body", name, value, "string_type", "Input should be a valid string");
        }
        String text = strip ? value.textValue().strip() : value.textValue();
        return length("body", name, value, text, min, max);
    }

    public static String length(String where, String name, Object input, String text, int min, int max) {
        int size = text.codePointCount(0, text.length());
        if (size < min) {
            throw bad(List.of(where, name), input, "string_too_short",
                "String should have at least " + min + " character" + (min == 1 ? "" : "s"),
                Map.of("min_length", min));
        }
        if (size > max) {
            throw bad(List.of(where, name), input, "string_too_long",
                "String should have at most " + max + " characters", Map.of("max_length", max));
        }
        return text;
    }

    public static long number(String where, String name, Object input, long min, long max) {
        BigInteger number = parseInteger(where, name, input);
        if (number.compareTo(BigInteger.valueOf(min)) < 0) throw bad(List.of(where, name), input, "greater_than_equal",
            "Input should be greater than or equal to " + min, Map.of("ge", min));
        if (number.compareTo(BigInteger.valueOf(max)) > 0) throw bad(List.of(where, name), input, "less_than_equal",
            "Input should be less than or equal to " + max, Map.of("le", max));
        return number.longValue();
    }

    private static BigInteger parseInteger(String where, String name, Object input) {
        if (!(input instanceof JsonNode value)) return integerText(where, name, input, input.toString());
        if (value.isTextual()) return integerText(where, name, input, value.textValue());
        if (value.isBoolean()) return value.booleanValue() ? BigInteger.ONE : BigInteger.ZERO;
        if (value.isIntegralNumber()) return value.bigIntegerValue();
        if (!value.isFloatingPointNumber()) throw bad(where, name, input, "int_type", "Input should be a valid integer");
        try {
            return value.decimalValue().toBigIntegerExact();
        } catch (ArithmeticException | NumberFormatException error) {
            throw bad(where, name, input, "int_from_float", "Input should be a valid integer, got a number with a fractional part");
        }
    }

    private static BigInteger integerText(String where, String name, Object input, String text) {
        String value = text.strip();
        int decimal = value.indexOf('.');
        String whole = decimal < 0 ? value : value.substring(0, decimal);
        if (!whole.matches("[+-]?[0-9][0-9_]*") || whole.endsWith("_") || whole.contains("__")
            || (decimal >= 0 && !value.substring(decimal + 1).matches("0+"))) {
            throw bad(where, name, input, "int_parsing", "Input should be a valid integer, unable to parse string as an integer");
        }
        return new BigInteger(whole.replace("_", ""));
    }

    public static String option(String where, String name, Object input, String... options) {
        String value = input instanceof JsonNode node ? node.asText() : input.toString();
        if (Arrays.asList(options).contains(value)) return value;
        String expected = "'" + String.join("', '", Arrays.copyOf(options, options.length - 1))
            + "' or '" + options[options.length - 1] + "'";
        throw bad(List.of(where, name), input, "literal_error",
            "Input should be " + expected, Map.of("expected", expected));
    }

    public static Boolean bool(JsonNode body, String name, Boolean fallback) {
        JsonNode value = body.get(name);
        if (value == null) return fallback;
        if (!value.isValueNode() || value.isNull()) {
            throw bad("body", name, value, "bool_type", "Input should be a valid boolean");
        }
        return switch (value.asText().toLowerCase(java.util.Locale.ROOT)) {
            case "true", "1", "on", "t", "yes", "y" -> true;
            case "false", "0", "off", "f", "no", "n" -> false;
            default -> throw bad("body", name, value, "bool_parsing",
                "Input should be a valid boolean, unable to interpret input");
        };
    }

    public static boolean supplied(JsonNode body, String name) {
        return body.hasNonNull(name);
    }

    public static HttpError missing(String... path) {
        return bad(List.of(path), null, "missing", "Field required", null);
    }

    public static HttpError bad(String where, String name, Object input, String type, String message) {
        return bad(List.of(where, name), input, type, message, null);
    }

    public static HttpError bad(List<?> path, Object input, String type, String message, Object context) {
        Map<String, Object> detail = Payload.of("type", type, "loc", path, "msg", message, "input", input);
        if (context != null) detail.put("ctx", context);
        return new HttpError(List.of(detail));
    }
}
