package com.subhamviky.e2a;

import com.subhamviky.e2a.agent.BaseAgent;
import com.subhamviky.e2a.core.RequestContext;
import com.subhamviky.e2a.llm.LlmResponse;
import com.subhamviky.e2a.llm.SimulatedLlmService;
import org.junit.jupiter.api.Test;

import java.util.HashMap;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.*;

/** A hook that a model step needs is missed before the model is called (E2A-087). */
class ModelHooksTest {

    static class OnlyMessages extends BaseAgent {
        @Override
        protected List<Map<String, String>> buildMessages(Map<String, Object> state, RequestContext ctx) {
            return List.of(Map.of("role", "user", "content", "x"));
        }
    }

    static class NoFallback extends OnlyMessages {
        @Override
        protected double evaluateOutput(LlmResponse response, Map<String, Object> state, RequestContext ctx) {
            return 1.0;
        }
    }

    static class NoEvaluation extends OnlyMessages {
        @Override
        protected Object fallback(Map<String, Object> state, RequestContext ctx) {
            return "sorry";
        }
    }

    static class Complete extends NoFallback {
        @Override
        protected Object fallback(Map<String, Object> state, RequestContext ctx) {
            return "sorry";
        }
    }

    final SimulatedLlmService model = new SimulatedLlmService("ok");

    Map<String, Object> run(BaseAgent agent) {
        return agent.run(new HashMap<>(), RequestContext.begin("t1"), E2AConfig.empty().withLlm(model));
    }

    void assertMissing(BaseAgent agent, String hooks) {
        Map<String, Object> s = run(agent);
        Map<?, ?> error = (Map<?, ?>) ((List<?>) s.get("errors")).get(0);
        assertEquals("IllegalStateException", error.get("type"));
        assertTrue(String.valueOf(error.get("message")).endsWith("has a model step: implement " + hooks), error.toString());
        assertEquals(List.of(), model.seen(), "the model was called");
        assertFalse(s.containsKey("tokens_used"));
    }

    @Test
    void theModelIsNotCalledWhenAHookIsMissing() {
        assertMissing(new OnlyMessages(), "evaluateOutput and fallback");
        assertMissing(new NoFallback(), "fallback");
        assertMissing(new NoEvaluation(), "evaluateOutput");
    }

    @Test
    void anAgentWithInheritedHooksOrWithoutAModelStepStillRuns() {
        assertEquals("ACCEPTED", run(new Complete()).get("evaluation"));
        assertEquals("ACCEPTED", run(new Complete() { }).get("evaluation"));
        Map<String, Object> s = run(new OnlyMessages() {
            @Override
            protected List<Map<String, String>> buildMessages(Map<String, Object> state, RequestContext ctx) {
                return null;
            }
        });
        assertFalse(s.containsKey("errors"), String.valueOf(s.get("errors")));
        assertEquals(1, model.seen().stream().distinct().count());
    }
}
