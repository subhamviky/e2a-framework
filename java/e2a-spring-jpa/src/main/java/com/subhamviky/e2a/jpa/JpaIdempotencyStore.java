package com.subhamviky.e2a.jpa;

import com.subhamviky.e2a.core.Claim;
import com.subhamviky.e2a.core.ClaimStatus;
import com.subhamviky.e2a.core.IdempotencyStore;
import com.subhamviky.e2a.jpa.IdempotencyRecord.Status;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.support.TransactionTemplate;

import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Optional;

/**
 * E2A's {@link IdempotencyStore} on a database table ({@code idempotency_record}, see
 * {@code com/subhamviky/e2a/jpa/schema.sql}): the INSERT of the (tenant, key) row is the atomic
 * claim, so two concurrent callers can never both execute the same request. Each call runs in
 * its own transaction, independent of the caller's. A key whose work failed is taken over by one
 * conditional UPDATE, so of several retries exactly one runs (v1.21.0). A claim older than the
 * lease answers RECOVERY_REQUIRED: its owner died, and what it did is not known.
 */
public class JpaIdempotencyStore implements IdempotencyStore {

    /** The column widths of schema.sql. */
    private static final int MAX_TENANT = 40;
    private static final int MAX_KEY = 100;

    private final IdempotencyRecordRepository repository;
    private final TransactionTemplate tx;
    private final Duration lease;

    public JpaIdempotencyStore(IdempotencyRecordRepository repository, PlatformTransactionManager txManager) {
        this(repository, txManager, DEFAULT_LEASE);
    }

    public JpaIdempotencyStore(IdempotencyRecordRepository repository, PlatformTransactionManager txManager, Duration lease) {
        this.repository = repository;
        this.lease = lease;
        this.tx = new TransactionTemplate(txManager);
        this.tx.setPropagationBehavior(TransactionDefinition.PROPAGATION_REQUIRES_NEW);
    }

    /**
     * @throws IllegalArgumentException when the tenant or the key does not fit into its column (v1.23.0):
     *     nothing was claimed, and the same request can never be
     */
    @Override
    public Claim claim(String tenantId, String key, String fingerprint) {
        DataIntegrityViolationException refused = null;
        for (int attempt = 0; attempt < 2; attempt++) {     // twice: the row we lost to may have been rolled back
            try {
                tx.executeWithoutResult(s -> repository.saveAndFlush(new IdempotencyRecord(tenantId, key, fingerprint)));
                return Claim.of(ClaimStatus.CLAIMED);
            } catch (DataIntegrityViolationException e) {
                refused = e;                                // usually: someone claimed this key before us
            }
            Claim existing = existingClaim(tenantId, key, fingerprint);
            if (existing != null) {
                return existing;
            }
            // Only now, so that a table with wider columns keeps working
            requireFits("tenant", tenantId, MAX_TENANT, refused);
            requireFits("idempotency key", key, MAX_KEY, refused);
        }
        throw refused;
    }

    private static void requireFits(String field, String value, int max, RuntimeException cause) {
        if (value != null && value.length() > max) {
            throw new IllegalArgumentException("The " + field + " has " + value.length()
                    + " characters; at most " + max + " can be stored", cause);
        }
    }

    /** What the row of this key says, or null when there is no row. */
    private Claim existingClaim(String tenantId, String key, String fingerprint) {
        IdempotencyRecord.Key id = new IdempotencyRecord.Key(tenantId, key);
        return tx.execute(s -> {
            Optional<IdempotencyRecord> found = repository.findById(id);
            if (found.isEmpty()) {
                return null;
            }
            IdempotencyRecord existing = found.get();
            if (!existing.getFingerprint().equals(fingerprint)) {
                return Claim.of(ClaimStatus.CONFLICT);
            }
            return switch (existing.getStatus()) {
                case SUCCEEDED -> new Claim(ClaimStatus.REPLAY,
                        new Claim.StoredResult(existing.getHttpStatus(), existing.getResponseBody()));
                case IN_PROGRESS -> Claim.of(existing.getUpdatedAt().plus(lease).isBefore(Instant.now())
                        ? ClaimStatus.RECOVERY_REQUIRED : ClaimStatus.IN_PROGRESS);
                case UNKNOWN -> Claim.of(ClaimStatus.RECOVERY_REQUIRED);
                case FAILED -> Claim.of(move(id, List.of(Status.FAILED), Status.IN_PROGRESS)
                        ? ClaimStatus.CLAIMED : ClaimStatus.IN_PROGRESS);   // another retry was faster
            };
        });
    }

    @Override
    public void complete(String tenantId, String key, int status, String body) {
        tx.executeWithoutResult(s -> repository.findById(new IdempotencyRecord.Key(tenantId, key)).ifPresent(r -> {
            r.succeed(status, body);
            repository.save(r);
        }));
    }

    @Override
    public void fail(String tenantId, String key) {
        tx.executeWithoutResult(s -> move(new IdempotencyRecord.Key(tenantId, key),
                List.of(Status.IN_PROGRESS, Status.UNKNOWN, Status.FAILED), Status.FAILED));
    }

    @Override
    public void requireRecovery(String tenantId, String key) {
        tx.executeWithoutResult(s -> move(new IdempotencyRecord.Key(tenantId, key),
                List.of(Status.IN_PROGRESS), Status.UNKNOWN));
    }

    private boolean move(IdempotencyRecord.Key id, List<Status> from, Status to) {
        return repository.move(id.tenantId(), id.idempotencyKey(), from, to, Instant.now()) == 1;
    }
}
