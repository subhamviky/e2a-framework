package com.subhamviky.e2a.tool;

import com.subhamviky.e2a.core.PhysicalOutcome;
import com.subhamviky.e2a.core.RequestContext;

import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Set;

/** What {@link ReadAccess} and {@link ModifyAccess} share: lookup, kind and policy checks. */
abstract sealed class ToolAccess permits ReadAccess, ModifyAccess {

    private final RequestContext ctx;
    private final Map<String, ToolService> tools;
    private final Set<String> allowed;            // null = every tool

    ToolAccess(RequestContext ctx, Map<String, ToolService> tools, Set<String> allowed) {
        this.ctx = ctx;
        this.tools = tools == null ? Map.of() : tools;
        this.allowed = allowed;
    }

    abstract boolean material();

    ToolResult invoke(String name, Map<String, Object> payload, String idempotencyKey) {
        ToolService tool = tools.get(name);
        if (tool == null) {
            throw new ToolDenied("no tool named '" + name + "'");
        }
        if (allowed != null && !allowed.contains(name)) {
            throw new ToolDenied("tool '" + name + "' is not allowed for this agent"
                    + " (check its exact name in the governance tool policy)");
        }
        if (tool.material() != material()) {
            throw new ToolDenied("tool '" + name + "' is " + (tool.material() ? "material" : "read-only")
                    + "; it cannot be called through " + (material() ? "io_modify" : "io_read"));
        }
        Map<String, Object> sent = payload == null ? Map.of() : Collections.unmodifiableMap(new LinkedHashMap<>(payload));
        beforeCall(name, sent, idempotencyKey);
        ToolResult result = send(tool, name, sent, idempotencyKey);
        afterCall(result);
        return result;
    }

    /** Checks of a material call that need the run, before anything is sent. */
    void beforeCall(String name, Map<String, Object> payload, String idempotencyKey) {
    }

    void afterCall(ToolResult result) {
    }

    /** Nothing after {@code tool.execute} may throw: the effect may already be there. */
    private ToolResult send(ToolService tool, String name, Map<String, Object> payload, String idempotencyKey) {
        Map<String, Object> body;
        try {
            body = tool.execute(payload, ctx, idempotencyKey);
        } catch (Exception transportFailure) {
            PhysicalOutcome outcome = material() ? PhysicalOutcome.UNKNOWN : PhysicalOutcome.NOT_COMMITTED;
            return new ToolResult(name, outcome, Map.of("error", String.valueOf(transportFailure.getMessage())));
        }
        if (!material()) {
            return new ToolResult(name, PhysicalOutcome.NOT_COMMITTED, body);
        }
        Object reported = body == null ? null : body.get("outcome");
        return new ToolResult(name, reported == null ? PhysicalOutcome.COMMITTED : outcomeOf(reported), body);
    }

    /** An outcome that cannot be read proves nothing, so it is UNKNOWN. */
    private static PhysicalOutcome outcomeOf(Object reported) {
        for (PhysicalOutcome known : PhysicalOutcome.values()) {
            if (known == reported || known.name().equals(reported)) {
                return known;
            }
        }
        return PhysicalOutcome.UNKNOWN;
    }

    RequestContext ctx() {
        return ctx;
    }
}
