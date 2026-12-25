package com.subhamviky.e2a.governance;

import com.subhamviky.e2a.core.RequestContext;

import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * The governance of a service: ordered stages and, optionally, which tools each agent may use.
 * Stages of a phase run in order; the first refusal stops the request.
 *
 * <p>Where a tool policy exists, it has to name every agent that uses a tool (v1.24.0): an agent that it does
 * not name, a new one or one with a misspelled name, gets no tool. An empty policy limits nobody.
 */
public final class Governance {

    private final List<Stage> stages;
    private final Map<String, Set<String>> toolPolicy;    // agent name -> tools; empty = no policy

    public Governance(List<Stage> stages, Map<String, Set<String>> toolPolicy) {
        this.stages = List.copyOf(stages);
        this.toolPolicy = Map.copyOf(toolPolicy);
    }

    public static Governance none() {
        return new Governance(List.of(), Map.of());
    }

    public void enforce(Phase phase, Map<String, Object> state, RequestContext ctx) {
        for (Stage stage : stages) {
            if (stage.phase() == phase) {
                stage.check(state, ctx);
            }
        }
    }

    /** The tools an agent may call; none when the policy does not name the agent, null (no limit) without a policy. */
    public Set<String> allowedTools(String agent) {
        return toolPolicy.isEmpty() ? null : toolPolicy.getOrDefault(agent, Set.of());
    }

    public List<Stage> stages() {
        return stages;
    }
}
