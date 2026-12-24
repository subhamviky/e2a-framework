package com.subhamviky.e2a;

import com.subhamviky.e2a.agent.BaseAgent;
import com.subhamviky.e2a.core.Deadline;
import com.subhamviky.e2a.core.InMemoryIdempotencyStore;
import com.subhamviky.e2a.core.RequestContext;
import com.subhamviky.e2a.governance.ApprovalStage;
import com.subhamviky.e2a.governance.CapacityStage;
import com.subhamviky.e2a.governance.Governance;
import com.subhamviky.e2a.tool.ModifyAccess;
import com.subhamviky.e2a.tool.ReadAccess;
import com.subhamviky.e2a.tool.ToolResult;
import com.subhamviky.e2a.tool.ToolService;
import com.subhamviky.e2a.workflow.BaseWorkflow;
import com.subhamviky.e2a.workflow.Step;
import com.subhamviky.e2a.workflow.Steps;
import org.junit.jupiter.api.Test;

import java.time.Duration;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.*;

/** One request makes one posting, whatever fails around it (E2A-030, 031, 032, 041 to 044 and 046). */
class OneEffectTest {

    /** A ledger that does not recognise repeated keys, so every second call would be a second posting. */
    static class Ledger implements ToolService {
        final List<String> keys = new ArrayList<>();
        Map<String, Object> answer = Map.of("posting_id", "P1");
        boolean timesOut;

        @Override
        public boolean material() {
            return true;
        }

        @Override
        public Map<String, Object> execute(Map<String, Object> payload, RequestContext ctx, String key) throws Exception {
            keys.add(key);
            if (timesOut) {
                throw new java.net.SocketTimeoutException("read timed out");
            }
            return answer;
        }
    }

    static class Post extends BaseAgent {
        final String tool;

        Post(String tool) {
            this.tool = tool;
        }

        @Override
        protected List<Map<String, String>> buildMessages(Map<String, Object> state, RequestContext ctx) {
            return null;
        }

        @Override
        protected List<ToolResult> act(Map<String, Object> state, RequestContext ctx, ModifyAccess io) {
            return List.of(io.call(tool, Map.of("amount", 10)));
        }
    }

    /** A step without an effect; it runs what the test gives it. */
    static class Quiet extends BaseAgent {
        final Runnable body;

        Quiet(Runnable body) {
            this.body = body;
        }

        @Override
        protected void prepare(Map<String, Object> state, RequestContext ctx, ReadAccess io) {
            body.run();
        }

        @Override
        protected List<Map<String, String>> buildMessages(Map<String, Object> state, RequestContext ctx) {
            return null;
        }
    }

    static BaseWorkflow flow(Steps steps) {
        return new BaseWorkflow() {
            @Override
            protected Steps buildWorkflow(RequestContext ctx) {
                return steps;
            }
        };
    }

    static void boom() {
        throw new IllegalStateException("boom");
    }

    final Ledger ledger = new Ledger();
    final Ledger fees = new Ledger();
    E2AConfig config = E2AConfig.empty().withTool("post", ledger).withTool("fee", fees)
            .withIdempotencyStore(new InMemoryIdempotencyStore());

    static Map<String, Object> request() {
        return new HashMap<>(Map.of("invoice", "7"));
    }

    static RequestContext k1() {
        return RequestContext.begin("t1").withIdempotencyKey("k1");
    }

    Map<String, Object> run(BaseWorkflow flow) {
        return flow.execute(request(), k1(), config);
    }

    // ---- E2A-030: a posting that was made, or may have been made

    @Test
    void aLaterStepThatFailsDoesNotFreeTheKeyOfAMadePosting() {
        BaseWorkflow flow = flow(Steps.of(Step.of("post", new Post("post")).materialStep(), Step.of("tell", new Quiet(OneEffectTest::boom))));
        Map<String, Object> first = run(flow);
        assertEquals("FAILED", first.get("status"));
        assertEquals("COMMITTED", first.get("outcome"));
        Map<String, Object> again = run(flow);
        assertEquals("REPLAYED", again.get("status"));
        assertEquals("COMMITTED", again.get("outcome"));
        assertEquals(1, ledger.keys.size());
    }

    @Test
    void aStepThatFailsAfterItsOwnPostingDoesNotFreeTheKey() {
        BaseWorkflow flow = flow(Steps.of(Step.of("post", new Post("post") {
            @Override
            protected List<ToolResult> act(Map<String, Object> state, RequestContext ctx, ModifyAccess io) {
                super.act(state, ctx, io);
                throw new IllegalStateException("after the posting");
            }
        }).materialStep()));
        Map<String, Object> first = run(flow);
        assertEquals("FAILED", first.get("status"));
        assertEquals("COMMITTED", first.get("outcome"));
        assertEquals("REPLAYED", run(flow).get("status"));
        assertEquals(1, ledger.keys.size());
    }

    @Test
    void anUnknownPostingIsNotSentAgain() {
        ledger.timesOut = true;
        BaseWorkflow flow = flow(Steps.of(Step.of("post", new Post("post")).materialStep()));
        for (int i = 0; i < 3; i++) {
            assertEquals("RECOVERY_REQUIRED", run(flow).get("status"));
        }
        assertEquals(1, ledger.keys.size());
    }

    @Test
    void anUnknownPostingThatActDoesNotReturnStillCounts() {
        ledger.timesOut = true;
        BaseWorkflow flow = flow(Steps.of(Step.of("post", new Post("post") {
            @Override
            protected List<ToolResult> act(Map<String, Object> state, RequestContext ctx, ModifyAccess io) {
                super.act(state, ctx, io);
                return List.of();
            }
        }).materialStep()));
        assertEquals("RECOVERY_REQUIRED", run(flow).get("status"));
        assertEquals("RECOVERY_REQUIRED", run(flow).get("status"));
        assertEquals(1, ledger.keys.size());
    }

    @Test
    void anApprovalNeededAfterAPostingHoldsTheKey() {
        config = config.withGovernance(new Governance(List.of(new ApprovalStage((s, c) -> !fees.keys.isEmpty() || !ledger.keys.isEmpty())), Map.of()));
        BaseWorkflow flow = flow(Steps.of(Step.of("post", new Post("post")).materialStep(), Step.of("fee", new Post("fee")).materialStep()));
        Map<String, Object> first = run(flow);
        assertEquals("RECOVERY_REQUIRED", first.get("status"));
        assertEquals("COMMITTED", first.get("outcome"));
        assertEquals("RECOVERY_REQUIRED", run(flow).get("status"));
        assertEquals(1, ledger.keys.size());
        assertEquals(0, fees.keys.size());
    }

    @Test
    void aResultThatCannotBePreparedForTheReplayDoesNotFreeTheKey() {
        BaseWorkflow flow = new BaseWorkflow() {
            @Override
            protected Steps buildWorkflow(RequestContext ctx) {
                return Steps.of(Step.of("post", new Post("post")).materialStep());
            }

            @Override
            protected String replayableResult(Map<String, Object> state, RequestContext ctx) {
                throw new IllegalStateException("not serialisable");
            }
        };
        assertEquals("COMPLETED", run(flow).get("status"));
        assertEquals("REPLAYED", run(flow).get("status"));
        assertEquals(1, ledger.keys.size());
    }

    // ---- E2A-031: the ledger's answer

    @Test
    void anEmptyFieldInTheAnswerIsNotAFailure() {
        ledger.answer = new HashMap<>();
        ledger.answer.put("posting_id", "P1");
        ledger.answer.put("warning", null);
        BaseWorkflow flow = flow(Steps.of(Step.of("post", new Post("post")).materialStep()));
        assertEquals("COMPLETED", run(flow).get("status"));
        assertEquals("REPLAYED", run(flow).get("status"));
        assertEquals(1, ledger.keys.size());
    }

    @Test
    void anOutcomeTextThatE2ADoesNotKnowIsUnknown() {
        ledger.answer = Map.of("outcome", "maybe");
        BaseWorkflow flow = flow(Steps.of(Step.of("post", new Post("post")).materialStep()));
        Map<String, Object> first = run(flow);
        assertEquals("RECOVERY_REQUIRED", first.get("status"));
        assertEquals("UNKNOWN", first.get("outcome"));
        assertEquals("RECOVERY_REQUIRED", run(flow).get("status"));
        assertEquals(1, ledger.keys.size());
    }

    // ---- E2A-032: a posting that never happened

    @Test
    void aPassedDeadlineIsNotCompletedAndTheRetryPostsOnce() {
        BaseWorkflow flow = flow(Steps.of(Step.of("post", new Post("post")).materialStep()));
        Map<String, Object> late = flow.execute(request(), k1().withDeadline(Deadline.after(Duration.ofMillis(-1))), config);
        assertEquals("FAILED", late.get("status"));
        assertEquals(true, late.get("deadline_exceeded"));
        assertEquals("COMPLETED", run(flow).get("status"));
        assertEquals("REPLAYED", run(flow).get("status"));
        assertEquals(1, ledger.keys.size());
    }

    @Test
    void anUnknownPostingStopsTheWorkflow() {
        ledger.timesOut = true;
        BaseWorkflow flow = flow(Steps.of(Step.of("post", new Post("post")).materialStep(), Step.of("fee", new Post("fee")).materialStep()));
        Map<String, Object> first = run(flow);
        assertEquals("RECOVERY_REQUIRED", first.get("status"));
        assertEquals("UNKNOWN", first.get("outcome"));
        assertEquals(0, fees.keys.size());
    }

    @Test
    void aPostingTheLedgerRefusedKeepsItsOutcomeInTheReplay() {
        ledger.answer = Map.of("outcome", "NOT_COMMITTED", "reason", "account closed");
        BaseWorkflow flow = flow(Steps.of(Step.of("post", new Post("post")).materialStep()));
        assertEquals("COMPLETED", run(flow).get("status"));
        Map<String, Object> again = run(flow);
        assertEquals("REPLAYED", again.get("status"));
        assertEquals("NOT_COMMITTED", again.get("outcome"));
        assertEquals(1, ledger.keys.size());
    }

    // ---- E2A-041: a posting in a step that is not marked

    @Test
    void aPostingWithoutAClaimIsRefusedAndNamesTheStep() {
        Map<String, Object> s = run(flow(Steps.of(Step.of("forgotten", new Post("post")))));
        assertEquals("REFUSED", s.get("status"));
        assertTrue(String.valueOf(s.get("refusal")).contains("forgotten"), String.valueOf(s.get("refusal")));
        assertEquals(0, ledger.keys.size());
    }

    // ---- E2A-042: two payments under one key

    @Test
    void aSecondPaymentUnderTheSameKeyIsRefused() {
        BaseWorkflow flow = flow(Steps.of(Step.of("pay", new Post("post") {
            @Override
            protected List<ToolResult> act(Map<String, Object> state, RequestContext ctx, ModifyAccess io) {
                return List.of(io.call("post", Map.of("to", "alice")), io.call("post", Map.of("to", "bob")));
            }
        }).materialStep()));
        Map<String, Object> s = run(flow);
        assertEquals("REFUSED", s.get("status"));
        assertEquals("COMMITTED", s.get("outcome"), "alice was paid, and the state says so");
        assertEquals("REPLAYED", run(flow).get("status"));
        assertEquals(1, ledger.keys.size());
    }

    @Test
    void twoPaymentsWithTheirOwnKeysBothRun() {
        Map<String, Object> s = run(flow(Steps.of(Step.of("pay", new Post("post") {
            @Override
            protected List<ToolResult> act(Map<String, Object> state, RequestContext ctx, ModifyAccess io) {
                return List.of(io.call("post", Map.of("to", "alice"), "k1:1"), io.call("post", Map.of("to", "bob"), "k1:2"));
            }
        }).materialStep())));
        assertEquals("COMPLETED", s.get("status"));
        assertEquals(List.of("k1:1", "k1:2"), ledger.keys);
    }

    // ---- E2A-043: an agent with its own handleError

    @Test
    void aFailureIsAFailureWhateverHandleErrorDoes() {
        for (boolean throwing : new boolean[]{false, true}) {
            BaseAgent read = new Quiet(() -> {
                throw new IllegalStateException("ledger read failed");
            }) {
                @Override
                protected void handleError(Exception error, Map<String, Object> state, RequestContext ctx) {
                    if (throwing) {
                        throw new IllegalStateException("the alert failed too");
                    }
                    state.put("response", "Sorry, try later.");
                }
            };
            Map<String, Object> s = run(flow(Steps.of(Step.of("read", read), Step.of("post", new Post("post")).materialStep())));
            assertEquals("FAILED", s.get("status"));
            assertTrue(String.valueOf(s.get("errors")).contains("ledger read failed"));
            assertEquals(0, ledger.keys.size());
        }
    }

    // ---- E2A-044: a retry with the same map

    @Test
    void aRefusalFromAnEarlierTryDoesNotStick() {
        AtomicInteger calls = new AtomicInteger();
        config = config.withGovernance(new Governance(List.of(new CapacityStage(() -> calls.incrementAndGet() > 1)), Map.of()));
        BaseWorkflow flow = flow(Steps.of(Step.of("post", new Post("post")).materialStep()));
        Map<String, Object> state = request();
        assertEquals("REFUSED", flow.execute(state, k1(), config).get("status"));
        assertEquals("COMPLETED", flow.execute(state, k1(), config).get("status"));
        assertFalse(state.containsKey("refusal"));
        assertEquals("REPLAYED", flow.execute(state, k1(), config).get("status"));
        assertEquals(1, ledger.keys.size());
    }

    // ---- E2A-046: a fact that changed

    @Test
    void aRepeatIsReplayedAlthoughAFactChanged() {
        AtomicInteger balance = new AtomicInteger(1000);
        BaseAgent read = new Quiet(() -> { }) {
            @Override
            protected void prepare(Map<String, Object> state, RequestContext ctx, ReadAccess io) {
                state.put("balance", balance.get());
            }
        };
        BaseWorkflow flow = flow(Steps.of(Step.of("read", read), Step.of("post", new Post("post")).materialStep()));
        assertEquals("COMPLETED", run(flow).get("status"));
        balance.set(500);
        assertEquals("REPLAYED", run(flow).get("status"));
        Map<String, Object> other = request();
        other.put("invoice", "8");
        assertEquals("CONFLICT", flow.execute(other, k1(), config).get("status"));
        assertEquals(1, ledger.keys.size());
    }
}
