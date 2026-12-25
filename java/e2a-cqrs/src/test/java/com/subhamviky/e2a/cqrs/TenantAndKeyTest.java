package com.subhamviky.e2a.cqrs;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.subhamviky.e2a.core.Claim;
import com.subhamviky.e2a.core.IdempotencyStore;
import com.subhamviky.e2a.core.InMemoryIdempotencyStore;
import jakarta.validation.Validation;
import org.junit.jupiter.api.Test;

import java.util.HashMap;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.*;

/** No caller gets the answer of another one (E2A-058, E2A-059, E2A-060). */
class TenantAndKeyTest {

    record Pay(String account, int amount) {
    }

    final AtomicInteger saved = new AtomicInteger();
    final Map<String, String> cache = new HashMap<>();

    class Accounts extends BaseQueryService<String, String> {
        @Override
        protected Optional<String> readFromCache(String cacheKey) {
            return Optional.ofNullable(cache.get(cacheKey));
        }

        @Override
        protected void writeToCache(String cacheKey, String value) {
            cache.put(cacheKey, value);
        }

        @Override
        protected Optional<String> executeDbRead(String id, String tenantId) {
            return Optional.of("account " + id + " of " + tenantId);
        }
    }

    class Invoices extends Accounts {
        @Override
        protected Optional<String> executeDbRead(String id, String tenantId) {
            return Optional.of("invoice " + id + " of " + tenantId);
        }
    }

    class Orchestrator extends BaseOrchestrator {
        Orchestrator(IdempotencyStore store) {
            super(store, new ObjectMapper());
        }

        @Override
        protected boolean isReadScenario(CqrsRequest request) {
            return request.action().startsWith("get");
        }

        @Override
        protected BaseQueryService<?, ?> getQueryService(String action) {
            return new Accounts();
        }

        @Override
        protected BaseCommandService<?> getCommandService(String action) {
            return new BaseCommandService<Pay>(Validation.buildDefaultValidatorFactory().getValidator(), 1000) {
                @Override
                protected CqrsResult executeBusinessLogic(Pay input, CommandContext context) {
                    saved.incrementAndGet();
                    return CqrsResult.of(201, Map.of("paid", input.amount()));
                }
            };
        }
    }

    static CqrsRequest pay(String tenant, String key) {
        return CqrsRequest.command("pay", new CommandContext(tenant, key, "c1"), new Pay("A", 5));
    }

    @Test
    void aCommandWithoutATenantOrAKeyIsRefusedAndNothingIsSaved() {
        Orchestrator o = new Orchestrator(new InMemoryIdempotencyStore());
        for (String missing : new String[] {null, "", "  "}) {
            for (int time = 0; time < 2; time++) {
                CqrsResult noKey = o.execute(pay("acme", missing));
                assertEquals(400, noKey.httpStatus());
                assertTrue(noKey.body().toString().contains("Idempotency-Key"));
                CqrsResult noTenant = o.execute(pay(missing, "k1"));
                assertEquals(400, noTenant.httpStatus());
                assertTrue(noTenant.body().toString().contains("tenant"));
            }
        }
        assertEquals(400, o.execute(CqrsRequest.command("pay", null, new Pay("A", 5))).httpStatus());
        assertEquals(0, saved.get());
        assertEquals(201, o.execute(pay("acme", "k1")).httpStatus());
        assertEquals(1, saved.get());
    }

    @Test
    void aQueryNeedsATenantButNoKey() {
        Orchestrator o = new Orchestrator(new InMemoryIdempotencyStore());
        assertEquals(400, o.execute(CqrsRequest.query("get", new CommandContext(null, null, "c1"), Map.of("id", "1"))).httpStatus());
        assertEquals(200, o.execute(CqrsRequest.query("get", new CommandContext("acme", null, "c1"), Map.of("id", "1"))).httpStatus());
    }

    @Test
    void aKeyThatTheStoreCannotHoldIsA400() {
        IdempotencyStore narrow = new IdempotencyStore() {
            @Override
            public Claim claim(String tenantId, String key, String fingerprint) {
                throw new IllegalArgumentException("The idempotency key has 101 characters; at most 100 can be stored");
            }

            @Override
            public void complete(String tenantId, String key, int status, String body) {
            }

            @Override
            public void fail(String tenantId, String key) {
            }
        };
        CqrsResult refused = new Orchestrator(narrow).execute(pay("acme", "k".repeat(101)));
        assertEquals(400, refused.httpStatus());
        assertTrue(refused.body().toString().contains("101 characters"));
        assertEquals(0, saved.get());
    }

    @Test
    void twoTenantsNeverShareACacheKey() {
        assertEquals("account eu:7 of acme", new Accounts().fetch("eu:7", "acme").orElseThrow());
        assertEquals("account 7 of acme:eu", new Accounts().fetch("7", "acme:eu").orElseThrow());
        assertEquals("invoice 7 of acme:eu", new Invoices().fetch("7", "acme:eu").orElseThrow());
        assertEquals("account eu:7 of acme", new Accounts().fetch("eu:7", "acme").orElseThrow());
        assertEquals(3, cache.size());
    }
}
