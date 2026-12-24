package com.subhamviky.e2a.core;

import java.time.Duration;

/**
 * One owner per tenant-scoped idempotency key. The claim is atomic: two concurrent callers can
 * never both get CLAIMED. The same key with a different fingerprint is a CONFLICT; a key whose
 * work failed may be claimed again.
 *
 * <p>A key whose outcome is not known answers RECOVERY_REQUIRED: after {@link #requireRecovery},
 * and when a claim is older than the store's lease because its owner died. It is never claimed
 * again by itself. Operations look in the system of record and settle the key: {@link #complete}
 * when the effect is there, {@link #fail} when it is not.
 */
public interface IdempotencyStore {

    /** How long a claim may stay in progress before it needs recovery. */
    Duration DEFAULT_LEASE = Duration.ofMinutes(5);

    /** Stored in place of a result that could not be stored. Valid JSON. */
    String RESULT_NOT_STORED = "{\"result_not_stored\":true}";

    Claim claim(String tenantId, String key, String fingerprint);

    void complete(String tenantId, String key, int status, String body);

    /** The work did not have its effect: the key may be claimed again. Does nothing to a completed key. */
    void fail(String tenantId, String key);

    /**
     * The work may have had its effect: no caller may claim the key until it is settled. A store
     * written before v1.21.0 keeps the default, which leaves the claim in progress; that also
     * stops a second run.
     */
    default void requireRecovery(String tenantId, String key) {
    }
}
