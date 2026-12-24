package com.subhamviky.e2a.tool;

import com.subhamviky.e2a.core.RequestContext;

import java.util.Map;
import java.util.Set;

/**
 * io_modify: material tools only, always with an idempotency key (derived from the request's key
 * and the tool name when none is given). A transport failure is UNKNOWN, never a silent retry.
 * Two calls of one tool in a request need their own keys: a second call with a used key and another
 * payload is refused, because a ledger that recognises the key would return the first result for it.
 */
public final class ModifyAccess extends ToolAccess {

    private final EffectLog effects;

    public ModifyAccess(RequestContext ctx, Map<String, ToolService> tools, Set<String> allowed) {
        this(ctx, tools, allowed, new EffectLog());
    }

    public ModifyAccess(RequestContext ctx, Map<String, ToolService> tools, Set<String> allowed, EffectLog effects) {
        super(ctx, tools, allowed);
        this.effects = effects;
    }

    @Override
    void beforeCall(String name, Map<String, Object> payload, String idempotencyKey) {
        effects.admit(name, payload, idempotencyKey);
    }

    @Override
    void afterCall(ToolResult result) {
        effects.record(result);
    }

    @Override
    boolean material() {
        return true;
    }

    public ToolResult call(String tool, Map<String, Object> payload) {
        String base = ctx().idempotencyKey() != null ? ctx().idempotencyKey() : ctx().correlationId();
        return invoke(tool, payload, base + ":" + tool);
    }

    public ToolResult call(String tool, Map<String, Object> payload, String idempotencyKey) {
        return invoke(tool, payload, idempotencyKey);
    }
}
