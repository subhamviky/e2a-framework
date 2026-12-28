package com.subhamviky.e2a.tool;

import com.subhamviky.e2a.core.PhysicalOutcome;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * What the material calls of one request really did. {@link ModifyAccess} writes it, so it is right
 * also when an agent fails after its posting, does not return a result, or calls
 * tools from several threads. The workflow settles the
 * request's key on it. Part of the runtime; an application does not need it.
 */
public final class EffectLog {

    private final Map<String, Map<String, Object>> sent = new HashMap<>();     // key -> payload, for the whole request
    private final List<ToolResult> step = new ArrayList<>();
    private String refusal;
    private PhysicalOutcome verdict;
    private boolean failed;
    private boolean actSkipped;
    private boolean agentRan;

    /** Starts a step. {@code refusal} is the reason why the step may not change data, or null when it may. */
    public synchronized void beginStep(String refusal) {
        this.refusal = refusal;
        step.clear();
        verdict = null;
        failed = false;
        actSkipped = false;
    }

    synchronized void admit(String tool, Map<String, Object> payload, String key) {
        if (refusal != null) {
            throw new ToolDenied("tool '" + tool + "': " + refusal);
        }
        Map<String, Object> before = sent.putIfAbsent(String.valueOf(key), payload);
        if (before != null && !before.equals(payload)) {
            throw new ToolDenied("tool '" + tool + "' was already called with this key and another payload; "
                    + "give each call its own key: io.call(tool, payload, key)");
        }
    }

    synchronized void record(ToolResult result) {
        step.add(result);
    }

    /** The results {@code act} returned, and those it made but did not return. */
    public synchronized List<ToolResult> merge(List<ToolResult> returned) {
        List<ToolResult> all = new ArrayList<>(returned == null ? List.of() : returned);
        for (ToolResult made : step) {
            if (all.stream().noneMatch(r -> r == made)) {
                all.add(made);
            }
        }
        return all;
    }

    /** {@code confirm} finished; without a verdict from it, the recorded calls decide. */
    public synchronized void confirmed(PhysicalOutcome outcome) {
        verdict = outcome;
    }

    public synchronized void failed() {
        failed = true;
    }

    public synchronized void actSkipped() {
        actSkipped = true;
    }

    /** True when a hook of the step threw, whatever its handleError did with it. */
    public synchronized boolean hasFailed() {
        return failed;
    }

    /** True when the deadline had passed before the step could act. */
    public synchronized boolean wasActSkipped() {
        return actSkipped;
    }

    /** An agent of this request has run, so {@code response} and {@code errors} in the state may be its own. */
    public synchronized void agentRan() {
        agentRan = true;
    }

    public synchronized boolean hasAgentRun() {
        return agentRan;
    }

    /** The outcome of the step: null without a material call, UNKNOWN when its calls disagree. */
    public synchronized PhysicalOutcome outcome() {
        if (verdict != null || step.isEmpty()) {
            return verdict;
        }
        PhysicalOutcome first = step.get(0).outcome();
        return step.stream().allMatch(r -> r.outcome() == first) ? first : PhysicalOutcome.UNKNOWN;
    }
}
