package com.subhamviky.e2a.tool;

import com.subhamviky.e2a.core.PhysicalOutcome;

import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Map;

/** A tool's typed result: the physical outcome and the response body. */
public record ToolResult(String tool, PhysicalOutcome outcome, Map<String, Object> body) {

    public ToolResult {
        body = body == null ? Map.of() : Collections.unmodifiableMap(new LinkedHashMap<>(body));   // a field may be null
    }

    public Object get(String key) {
        return body.get(key);
    }
}
