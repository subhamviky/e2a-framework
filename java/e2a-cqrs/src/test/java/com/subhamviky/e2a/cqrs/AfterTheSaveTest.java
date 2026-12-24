package com.subhamviky.e2a.cqrs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.subhamviky.e2a.core.Claim;
import com.subhamviky.e2a.core.IdempotencyStore;
import com.subhamviky.e2a.core.InMemoryIdempotencyStore;
import jakarta.validation.Validation;
import org.junit.jupiter.api.Test;

import java.time.LocalDate;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.*;

/** A saved command is never run again, whatever fails after the save (E2A-034). */
class AfterTheSaveTest {

    record Pay(int amount) {
    }

    final AtomicInteger saved = new AtomicInteger();
    Object answer = Map.of("id", "P1");
    boolean cacheFails;
    boolean outboxFails;
    boolean conflict;

    class PayService extends BaseCommandService<Pay> {
        PayService() {
            super(Validation.buildDefaultValidatorFactory().getValidator(), 1000);
        }

        @Override
        protected CqrsResult executeBusinessLogic(Pay input, CommandContext context) {
            if (!conflict) {
                saved.incrementAndGet();
            }
            return CqrsResult.of(201, answer);
        }

        @Override
        protected void commitVersioned(CqrsResult result, CommandContext context) {
            if (conflict) {
                throw new IllegalStateException("the version changed");
            }
        }

        @Override
        protected void executeOutboxCommit(CqrsResult result, CommandContext context) {
            if (outboxFails) {
                throw new IllegalStateException("outbox down");
            }
        }

        @Override
        protected void synchronizeCache(CqrsResult result, CommandContext context) {
            if (cacheFails) {
                throw new IllegalStateException("redis down");
            }
        }
    }

    class Orchestrator extends BaseOrchestrator {
        Orchestrator(IdempotencyStore store) {
            super(store, new ObjectMapper());
        }

        @Override
        protected boolean isReadScenario(CqrsRequest request) {
            return false;
        }

        @Override
        protected BaseQueryService<?, ?> getQueryService(String action) {
            throw new AssertionError();
        }

        @Override
        protected BaseCommandService<?> getCommandService(String action) {
            return new PayService();
        }
    }

    static final CqrsRequest PAY = CqrsRequest.command("pay", new CommandContext("acme", "k1", "c1"), new Pay(10));

    /** As a table column of a limited length. */
    static IdempotencyStore refusing(int maxLength) {
        IdempotencyStore inner = new InMemoryIdempotencyStore();
        return new IdempotencyStore() {
            @Override
            public Claim claim(String tenantId, String key, String fingerprint) {
                return inner.claim(tenantId, key, fingerprint);
            }

            @Override
            public void complete(String tenantId, String key, int status, String body) {
                if (body.length() > maxLength) {
                    throw new IllegalStateException("value too long");
                }
                inner.complete(tenantId, key, status, body);
            }

            @Override
            public void fail(String tenantId, String key) {
                inner.fail(tenantId, key);
            }
        };
    }

    @Test
    void anAnswerThatIsTooLongIsNotSavedTwice() {
        answer = Map.of("lines", "x".repeat(200));
        Orchestrator o = new Orchestrator(refusing(100));
        assertEquals(201, o.execute(PAY).httpStatus());
        CqrsResult again = o.execute(PAY);
        assertTrue(again.replayed());
        assertEquals(201, again.httpStatus());
        assertTrue(((JsonNode) again.body()).get("result_not_stored").asBoolean());
        assertEquals(1, saved.get());
    }

    @Test
    void anAnswerThatCannotBeWrittenIsNotSavedTwice() {
        answer = Map.of("date", LocalDate.of(2026, 12, 24));                 // needs a module this ObjectMapper lacks
        Orchestrator o = new Orchestrator(new InMemoryIdempotencyStore());
        assertEquals(201, o.execute(PAY).httpStatus());
        assertTrue(o.execute(PAY).replayed());
        assertEquals(1, saved.get());
    }

    @Test
    void aStoreThatIsDownAfterTheSaveDoesNotFreeTheKey() {
        Orchestrator o = new Orchestrator(refusing(-1));
        assertEquals(201, o.execute(PAY).httpStatus());
        assertEquals(409, o.execute(PAY).httpStatus());
        assertEquals(1, saved.get());
    }

    @Test
    void aCacheFailureDoesNotFailTheCommand() {
        cacheFails = true;
        Orchestrator o = new Orchestrator(new InMemoryIdempotencyStore());
        assertEquals(201, o.execute(PAY).httpStatus());
        assertTrue(o.execute(PAY).replayed());
        assertEquals(1, saved.get());
    }

    @Test
    void anOutboxFailureAfterTheSaveNeedsRecovery() {
        outboxFails = true;
        Orchestrator o = new Orchestrator(new InMemoryIdempotencyStore());
        assertEquals("outbox down", assertThrows(IllegalStateException.class, () -> o.execute(PAY)).getMessage());
        CqrsResult again = o.execute(PAY);
        assertEquals(409, again.httpStatus());
        assertTrue(again.body().toString().contains("not known"));
        assertEquals(1, saved.get());
    }

    @Test
    void aVersionConflictStaysRetryable() {
        conflict = true;
        Orchestrator o = new Orchestrator(new InMemoryIdempotencyStore());
        assertThrows(IllegalStateException.class, () -> o.execute(PAY));
        conflict = false;
        assertEquals(201, o.execute(PAY).httpStatus());
        assertEquals(1, saved.get());
    }
}
