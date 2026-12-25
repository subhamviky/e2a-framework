package com.example.app;

import com.subhamviky.e2a.core.Claim;
import com.subhamviky.e2a.core.ClaimStatus;
import com.subhamviky.e2a.core.IdempotencyStore;
import com.subhamviky.e2a.jpa.IdempotencyRecordRepository;
import com.subhamviky.e2a.jpa.JpaIdempotencyStore;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.transaction.PlatformTransactionManager;

import java.time.Duration;
import java.util.List;
import java.util.concurrent.Callable;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.stream.IntStream;

import static org.junit.jupiter.api.Assertions.*;

@SpringBootTest(classes = TestApp.class)
class JpaIdempotencyStoreTest {

    @Autowired
    IdempotencyStore store;

    @Autowired
    AccountRepository accounts;

    @Autowired
    IdempotencyRecordRepository records;

    @Autowired
    PlatformTransactionManager transactions;

    @Test
    void theAutoConfigurationProvidesTheStoreAndKeepsTheApplicationsOwnEntities() {
        assertInstanceOf(JpaIdempotencyStore.class, store);
        Account a = new Account();
        a.id = "A1";
        accounts.save(a);
        assertTrue(accounts.findById("A1").isPresent());
    }

    @Test
    void claimCompleteReplayConflictAndRetryAfterFailure() {
        assertEquals(ClaimStatus.CLAIMED, store.claim("t", "k1", "f").status());
        assertEquals(ClaimStatus.IN_PROGRESS, store.claim("t", "k1", "f").status());
        store.complete("t", "k1", 201, "{\"ok\":true}");
        Claim replay = store.claim("t", "k1", "f");
        assertEquals(ClaimStatus.REPLAY, replay.status());
        assertEquals(201, replay.stored().status());
        assertEquals("{\"ok\":true}", replay.stored().body());
        assertEquals(ClaimStatus.CONFLICT, store.claim("t", "k1", "other").status());
        assertEquals(ClaimStatus.CLAIMED, store.claim("other-tenant", "k1", "x").status(), "keys are tenant-scoped");
        assertEquals(ClaimStatus.CLAIMED, store.claim("t", "k2", "f").status());
        store.fail("t", "k2");
        assertEquals(ClaimStatus.CLAIMED, store.claim("t", "k2", "f").status(), "a failed key may be claimed again");
    }

    @Test
    void concurrentClaimsHaveExactlyOneWinner() throws Exception {
        assertEquals(1, winners("race"));
    }

    @Test
    void concurrentRetriesOfAFailedKeyHaveExactlyOneWinner() throws Exception {
        for (int round = 0; round < 50; round++) {
            String key = "retry-" + round;
            assertEquals(ClaimStatus.CLAIMED, store.claim("t", key, "f").status());
            store.fail("t", key);
            assertEquals(1, winners(key), "round " + round);
        }
    }

    @Test
    void anUnknownOutcomeIsNeverClaimedAgainUntilItIsSettled() {
        store.claim("t", "u1", "f");
        store.requireRecovery("t", "u1");
        assertEquals(ClaimStatus.RECOVERY_REQUIRED, store.claim("t", "u1", "f").status());
        assertEquals(ClaimStatus.CONFLICT, store.claim("t", "u1", "other").status());
        store.complete("t", "u1", 201, "{}");
        assertEquals(ClaimStatus.REPLAY, store.claim("t", "u1", "f").status());
        store.fail("t", "u1");
        assertEquals(ClaimStatus.REPLAY, store.claim("t", "u1", "f").status(), "a late fail() cannot free a completed key");
        store.claim("t", "u2", "f");
        store.requireRecovery("t", "u2");
        store.fail("t", "u2");
        assertEquals(ClaimStatus.CLAIMED, store.claim("t", "u2", "f").status(), "settled as not done: free again");
    }

    @Test
    void aClaimOlderThanItsLeaseNeedsRecovery() throws Exception {
        IdempotencyStore shortLease = new JpaIdempotencyStore(records, transactions, Duration.ofMillis(50));
        shortLease.claim("t", "old", "f");
        Thread.sleep(120);
        assertEquals(ClaimStatus.RECOVERY_REQUIRED, shortLease.claim("t", "old", "f").status());
        assertEquals(ClaimStatus.IN_PROGRESS, store.claim("t", "old", "f").status(), "within the default lease");
    }

    @Test
    void aCommandWhoseAnswerIsTooLongIsSavedOnceAndReplayed() {
        assertThrows(RuntimeException.class, () -> {
            store.claim("t", "long", "f");
            store.complete("t", "long", 201, "x".repeat(4001));
        });
        store.complete("t", "long", 201, IdempotencyStore.RESULT_NOT_STORED);
        assertEquals(IdempotencyStore.RESULT_NOT_STORED, store.claim("t", "long", "f").stored().body());
    }

    /** E2A-058: this was answered IN_PROGRESS on the first try, and again on every other one. */
    @Test
    void aKeyOrTenantThatCannotBeStoredIsAClearError() {
        assertEquals(ClaimStatus.CLAIMED, store.claim("t".repeat(40), "k".repeat(100), "f").status());
        IllegalArgumentException key = assertThrows(IllegalArgumentException.class,
                () -> store.claim("t", "k".repeat(101), "f"));
        assertTrue(key.getMessage().contains("idempotency key has 101 characters"), key.getMessage());
        IllegalArgumentException tenant = assertThrows(IllegalArgumentException.class,
                () -> store.claim("t".repeat(41), "k", "f"));
        assertTrue(tenant.getMessage().contains("tenant has 41 characters"), tenant.getMessage());
    }

    @Test
    void anotherRefusalOfTheDatabaseIsNotReportedAsInProgress() {
        assertThrows(org.springframework.dao.DataIntegrityViolationException.class,
                () -> store.claim("t", "bad-fingerprint", "f".repeat(65)));
    }

    private long winners(String key) throws Exception {
        ExecutorService pool = Executors.newFixedThreadPool(12);
        CountDownLatch go = new CountDownLatch(1);
        List<Callable<ClaimStatus>> calls = IntStream.range(0, 24).<Callable<ClaimStatus>>mapToObj(i -> () -> {
            go.await();
            return store.claim("t", key, "f").status();
        }).toList();
        List<Future<ClaimStatus>> futures = calls.stream().map(pool::submit).toList();
        go.countDown();
        long winners = 0;
        for (Future<ClaimStatus> f : futures) {
            winners += f.get() == ClaimStatus.CLAIMED ? 1 : 0;
        }
        pool.shutdown();
        return winners;
    }
}
