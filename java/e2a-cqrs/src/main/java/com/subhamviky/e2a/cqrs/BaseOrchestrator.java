package com.subhamviky.e2a.cqrs;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.subhamviky.e2a.core.Claim;
import com.subhamviky.e2a.core.IdempotencyStore;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * E2A Deterministic CQRS profile, tier-2 lifecycle (Java realisation of
 * e2a_cqrs_base.BaseOrchestrator; e2a-java since 1.2.2). Routes reads to a query service and writes
 * to a command service behind an atomic idempotency claim. Never calls a model.
 *
 * <p>A saved command is never run again (v1.21.0). When its answer cannot be stored, a repeat gets
 * the stored HTTP status with the body {@code {"result_not_stored": true}}.
 */
public abstract class BaseOrchestrator {

    private static final Logger logger = LoggerFactory.getLogger(BaseOrchestrator.class);

    private final IdempotencyStore store;
    private final ObjectMapper json;

    protected BaseOrchestrator(IdempotencyStore store, ObjectMapper json) {
        this.store = store;
        this.json = json;
    }

    /**
     * Single public entry point. A request without a tenant, and a command without an idempotency key,
     * is refused with 400 (v1.23.0): such callers would share one key and get each other's answer.
     */
    public final CqrsResult execute(CqrsRequest request) {
        CommandContext ctx = request.context();
        if (ctx == null || isBlank(ctx.tenantId())) {
            return CqrsResult.error(400, "A tenant is required");
        }
        if (isReadScenario(request)) {
            return runQuery(request);
        }
        if (isBlank(ctx.idempotencyKey())) {
            return CqrsResult.error(400, "An Idempotency-Key is required");
        }
        String fingerprint = requestFingerprint(request);
        Claim claim;
        try {
            claim = store.claim(ctx.tenantId(), ctx.idempotencyKey(), fingerprint);
        } catch (IllegalArgumentException e) {                     // for example a key that is too long to store
            return CqrsResult.error(400, e.getMessage());
        }
        switch (claim.status()) {
            case REPLAY:
                return new CqrsResult(claim.stored().status(), parse(claim.stored().body()), true);
            case CONFLICT:
                return CqrsResult.error(409, "Idempotency-Key was already used with a different request");
            case IN_PROGRESS:
                return CqrsResult.error(409, "A request with this Idempotency-Key is still in progress");
            case CLAIMED:
                break;
            default:
                return CqrsResult.error(409, "The outcome of the first request with this Idempotency-Key is not known; "
                        + "it must be checked before the request can be repeated");
        }
        CqrsResult result;
        try {
            result = runCommand(request);
        } catch (CommandOutcomeUnknown e) {
            store.requireRecovery(ctx.tenantId(), ctx.idempotencyKey());
            handleError(e.failure(), request);
            throw e.failure();
        } catch (RuntimeException e) {
            store.fail(ctx.tenantId(), ctx.idempotencyKey());      // retryable: the client may resend the same key
            handleError(e, request);
            throw e;
        }
        storeResult(ctx, result);
        return result;
    }

    private static boolean isBlank(String value) {
        return value == null || value.isBlank();
    }

    /** The command is done: nothing that goes wrong here may free the key or fail the request. */
    private void storeResult(CommandContext ctx, CqrsResult result) {
        try {
            store.complete(ctx.tenantId(), ctx.idempotencyKey(), result.httpStatus(), write(result.body()));
            return;
        } catch (RuntimeException e) {                             // too long, not serialisable, or the store is down
            logger.error("result_not_stored: tenant {} correlation {}: {}", ctx.tenantId(), ctx.correlationId(), e.toString());
        }
        try {
            store.complete(ctx.tenantId(), ctx.idempotencyKey(), result.httpStatus(), IdempotencyStore.RESULT_NOT_STORED);
        } catch (RuntimeException e) {                             // stays in progress; needs recovery after its lease
            logger.error("claim_not_settled: tenant {} correlation {}: {}", ctx.tenantId(), ctx.correlationId(), e.toString());
        }
    }

    protected abstract boolean isReadScenario(CqrsRequest request);

    protected abstract BaseQueryService<?, ?> getQueryService(String action);

    protected abstract BaseCommandService<?> getCommandService(String action);

    /** Hook for logging or metrics on failures; the exception is re-thrown after it. */
    protected void handleError(RuntimeException error, CqrsRequest request) {
    }

    /** Stable hash of the command's business content: same key + different content = CONFLICT. */
    protected String requestFingerprint(CqrsRequest request) {
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256")
                    .digest((request.action() + "|" + write(request.payload())).getBytes(StandardCharsets.UTF_8));
            return HexFormat.of().formatHex(digest);
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    @SuppressWarnings({"unchecked", "rawtypes"})
    private CqrsResult runCommand(CqrsRequest request) {
        BaseCommandService service = getCommandService(request.action());
        return service.mutate(request.payload(), request.context());
    }

    @SuppressWarnings("unchecked")
    private CqrsResult runQuery(CqrsRequest request) {
        BaseQueryService<String, Object> service = (BaseQueryService<String, Object>) getQueryService(request.action());
        return service.fetch(request.params().get("id"), request.context().tenantId())
                .map(body -> CqrsResult.of(200, body))
                .orElseGet(() -> CqrsResult.error(404, "not found"));
    }

    private String write(Object value) {
        try {
            return json.writeValueAsString(value);
        } catch (JsonProcessingException e) {
            throw new IllegalStateException(e);
        }
    }

    private Object parse(String body) {
        try {
            return json.readTree(body);
        } catch (JsonProcessingException e) {
            throw new IllegalStateException(e);
        }
    }
}
