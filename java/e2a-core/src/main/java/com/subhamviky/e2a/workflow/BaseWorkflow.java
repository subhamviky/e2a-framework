package com.subhamviky.e2a.workflow;

import com.subhamviky.e2a.E2AConfig;
import com.subhamviky.e2a.agent.BaseAgent;
import com.subhamviky.e2a.core.Approval;
import com.subhamviky.e2a.core.ApprovalRequired;
import com.subhamviky.e2a.core.Claim;
import com.subhamviky.e2a.core.ClaimStatus;
import com.subhamviky.e2a.core.IdempotencyStore;
import com.subhamviky.e2a.core.PhysicalOutcome;
import com.subhamviky.e2a.core.RequestContext;
import com.subhamviky.e2a.tool.EffectLog;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;

/**
 * A workflow of declared steps (Python e2a.BaseWorkflow with Steps, design note 05). {@link #execute}
 * is final: all steps run under one request context and one idempotency claim, taken before the
 * first material step, so a read-only request takes none and a repeat of a material one is
 * REPLAYED as a whole. Each step is recorded in {@code state.steps}; a fallback or a refusal ends
 * the workflow; an approval pauses it ({@code status AWAITING_APPROVAL}).
 *
 * <p>The key is settled on what the material calls did, not on how the run ended (v1.21.0):
 * <ul>
 * <li>COMMITTED: the key is completed, also when a later step failed; a repeat is REPLAYED.</li>
 * <li>UNKNOWN: the workflow stops, the status is RECOVERY_REQUIRED, and so is every repeat until
 *     the key is settled ({@link IdempotencyStore}).</li>
 * <li>NOT_COMMITTED in a finished run: a business answer; a repeat is REPLAYED with that outcome.</li>
 * <li>No effect and not finished: the key is free for a retry.</li>
 * </ul>
 * After a pause without an effect, the approved request is a new {@code execute} with the same key
 * and {@link RequestContext#withApproval}. A pause after a posting cannot be continued, because this
 * runtime has no {@code resume()} yet: put the step that needs an approval before the first posting.
 */
public abstract class BaseWorkflow {

    private static final Logger log = LoggerFactory.getLogger(BaseWorkflow.class);

    /** Written by the runtime, so never part of the request's content. */
    private static final Set<String> BOOKKEEPING = Set.of("steps", "status", "response", "outcome", "refusal",
            "errors", "error", "evaluation", "confidence", "tokens_used", "latency_ms", "correlation_id", "tenant_id",
            "replayed", "approval_granted", "approved_by", "deadline_exceeded");
    /** Read as results of this run: a value from the request or from an earlier try must not count. */
    private static final Set<String> RESULTS = Set.of("outcome", "refusal", "errors", "error", "evaluation", "confidence",
            "replayed", "approval_granted", "approved_by", "deadline_exceeded");
    private static final String REQUEST_DIGEST = "e2a.request_digest";
    // The status a finished request is stored with, so that a replay can show its outcome.
    private static final int DONE = 200;
    private static final int DONE_COMMITTED = 201;
    private static final int DONE_NOT_COMMITTED = 422;

    public final Map<String, Object> execute(Map<String, Object> state, RequestContext ctx, E2AConfig config) {
        if (Boolean.TRUE.equals(state.get("approval_granted"))) {
            log.warn("workflow {}: the request contained approval_granted; it was removed", getClass().getSimpleName());
        }
        RESULTS.forEach(state::remove);
        ctx = ctx.withSettings(Map.of(REQUEST_DIGEST, digest(state)));      // the request as it came, before any step adds to it
        Steps steps = buildWorkflow(ctx);
        List<Map<String, Object>> records = new ArrayList<>();
        state.put("steps", records);
        IdempotencyStore store = config.idempotencyStore();
        int claimAt = steps.claimAt();
        String key = null;
        boolean claimed = false;
        String status = "COMPLETED";
        EffectLog effects = new EffectLog();
        PhysicalOutcome effect = null;
        try {
            for (int i = 0; i < steps.steps().size(); i++) {
                WorkflowStep step = steps.steps().get(i);
                if (i == claimAt && store != null) {
                    key = ctx.idempotencyKey() != null ? ctx.idempotencyKey() : generateIdempotencyKey(state, ctx);
                    ctx = ctx.withIdempotencyKey(key);
                    Claim claim = store.claim(ctx.tenantId(), key, requestFingerprint(state, ctx));
                    if (claim.status() == ClaimStatus.REPLAY) {
                        return replay(state, claim.stored());
                    }
                    if (claim.status() != ClaimStatus.CLAIMED) {
                        state.put("status", claim.status().name());
                        return state;
                    }
                    claimed = true;
                }
                if (step.when() != null && !step.when().test(state)) {
                    records.add(record(step.name(), "-", "SKIPPED", 0));
                    continue;
                }
                BaseAgent agent = step.agentFor(state);
                Approval approval = ctx.approval() != null && ctx.approval().step().equals(step.name()) ? ctx.approval() : null;
                if (approval != null) {
                    state.put("approved_by", approval.approvedBy());
                }
                effects.beginStep(store == null || claimed ? null : "step '" + step.name()
                        + "' changes data before the request holds its key; mark it with materialStep()");
                Object reported = state.get("outcome");
                long start = System.nanoTime();
                boolean paused = false;
                try {
                    agent.run(state, ctx.withApproval(approval), config, effects);
                } catch (ApprovalRequired pause) {
                    paused = true;
                }
                effect = worse(effect, effects.outcome() != null ? effects.outcome() : ownReport(state, reported));
                String outcome = paused ? "PAUSED"
                        : state.containsKey("refusal") ? "REFUSED"
                        : "FALLBACK".equals(state.get("evaluation")) ? "FALLBACK"
                        : effects.hasFailed() || effects.wasActSkipped() || state.containsKey("errors") ? "FAILED" : "DONE";
                records.add(record(step.name(), agent.getClass().getSimpleName(), outcome, start));
                if (paused) {
                    status = "AWAITING_APPROVAL";
                    if (effect == PhysicalOutcome.COMMITTED) {
                        status = "RECOVERY_REQUIRED";
                        state.put("error", "step '" + step.name() + "' needs an approval after an earlier step has posted; "
                                + "it cannot be continued, so the request needs a person");
                    }
                    break;
                }
                if (effect == PhysicalOutcome.UNKNOWN) {
                    break;
                }
                if (!"DONE".equals(outcome)) {
                    status = outcome;
                    break;
                }
                if (step.stopIf() != null && step.stopIf().test(state)) {
                    break;
                }
            }
        } catch (RuntimeException error) {
            status = "FAILED";
            handleError(error, state, ctx);
        }
        if (effect == PhysicalOutcome.UNKNOWN) {
            status = "RECOVERY_REQUIRED";                 // never replay or retry an unknown outcome blindly
        }
        if (effect != null) {
            state.put("outcome", effect.name());
        }
        state.put("status", status);
        if (claimed) {
            try {
                settle(store, state, ctx, key, status, effect);
            } catch (RuntimeException storeFailure) {     // the claim stays in progress and needs recovery after its lease
                log.error("workflow {}: key {} could not be settled: {}", getClass().getSimpleName(), key, storeFailure.toString());
            }
        }
        return state;
    }

    private void settle(IdempotencyStore store, Map<String, Object> state, RequestContext ctx, String key, String status,
                        PhysicalOutcome effect) {
        if ("RECOVERY_REQUIRED".equals(status)) {
            store.requireRecovery(ctx.tenantId(), key);
        } else if (effect == PhysicalOutcome.COMMITTED || "COMPLETED".equals(status)) {
            int code = effect == null ? DONE : effect == PhysicalOutcome.COMMITTED ? DONE_COMMITTED : DONE_NOT_COMMITTED;
            try {
                store.complete(ctx.tenantId(), key, code, replayableResult(state, ctx));
            } catch (RuntimeException notStored) {        // the work is done: never free the key for this
                log.error("workflow {}: the result could not be stored for a replay: {}", getClass().getSimpleName(), notStored.toString());
                store.complete(ctx.tenantId(), key, code, IdempotencyStore.RESULT_NOT_STORED);
            }
        } else {
            store.fail(ctx.tenantId(), key);
        }
    }

    private static Map<String, Object> replay(Map<String, Object> state, Claim.StoredResult stored) {
        state.put("response", stored.body());
        if (stored.status() == DONE_COMMITTED || stored.status() == DONE_NOT_COMMITTED) {
            state.put("outcome", (stored.status() == DONE_COMMITTED ? PhysicalOutcome.COMMITTED : PhysicalOutcome.NOT_COMMITTED).name());
        }
        state.put("replayed", true);
        state.put("status", "REPLAYED");
        return state;
    }

    /** UNKNOWN stays UNKNOWN; COMMITTED stays COMMITTED unless something is UNKNOWN. */
    private static PhysicalOutcome worse(PhysicalOutcome run, PhysicalOutcome step) {
        for (PhysicalOutcome o : List.of(PhysicalOutcome.UNKNOWN, PhysicalOutcome.COMMITTED, PhysicalOutcome.NOT_COMMITTED)) {
            if (run == o || step == o) {
                return o;
            }
        }
        return null;
    }

    /** An agent with an effect outside io_modify may write state.outcome itself. */
    private static PhysicalOutcome ownReport(Map<String, Object> state, Object before) {
        Object now = state.get("outcome");
        if (now == null || now.equals(before)) {
            return null;
        }
        for (PhysicalOutcome known : PhysicalOutcome.values()) {
            if (known.name().equals(now.toString())) {
                return known;
            }
        }
        return PhysicalOutcome.UNKNOWN;
    }

    private static Map<String, Object> record(String step, String agent, String status, long start) {
        Map<String, Object> r = new LinkedHashMap<>();
        r.put("step", step);
        r.put("agent", agent);
        r.put("status", status);
        r.put("latency_ms", start == 0 ? 0 : (System.nanoTime() - start) / 1_000_000);
        return r;
    }

    /** The declared steps. */
    protected abstract Steps buildWorkflow(RequestContext ctx);

    /** A deterministic key from the business content, when the client sent none. Needed for a material step. */
    protected String generateIdempotencyKey(Map<String, Object> state, RequestContext ctx) {
        throw new IllegalStateException(getClass().getSimpleName()
                + " has a material step and the request has no idempotency key: implement generateIdempotencyKey");
    }

    /**
     * Same key + a different fingerprint = CONFLICT. Default: SHA-256 of the business fields of the
     * request as it came in, so a fact that a step read cannot turn a repeat into a conflict. An
     * override is called before the first material step and may use what the steps before it found.
     */
    protected String requestFingerprint(Map<String, Object> state, RequestContext ctx) {
        return ctx.setting(REQUEST_DIGEST, null) instanceof String digest ? digest : digest(state);
    }

    private static String digest(Map<String, Object> state) {
        Map<String, Object> business = new TreeMap<>();
        state.forEach((k, v) -> {
            if (!BOOKKEEPING.contains(k)) {
                business.put(k, v);
            }
        });
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(business.toString().getBytes(StandardCharsets.UTF_8));
            return HexFormat.of().formatHex(digest);
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    /** What a replay returns. Default: the response. */
    protected String replayableResult(Map<String, Object> state, RequestContext ctx) {
        return String.valueOf(state.get("response"));
    }

    /** Map a failure to the caller's shape. Must not throw. */
    protected void handleError(RuntimeException error, Map<String, Object> state, RequestContext ctx) {
        state.put("error", error.getClass().getSimpleName() + ": " + error.getMessage());
    }
}
