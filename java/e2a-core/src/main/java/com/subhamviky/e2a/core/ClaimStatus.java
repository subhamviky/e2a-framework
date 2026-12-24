package com.subhamviky.e2a.core;

/** Outcome of an idempotency claim. Only CLAIMED allows the work: test for it, and treat every other value as "do not run". */
public enum ClaimStatus {
    CLAIMED,           // the caller owns the work: execute it
    REPLAY,            // already succeeded: return the stored result
    CONFLICT,          // same key, different request content
    IN_PROGRESS,       // another caller holds the claim right now
    RECOVERY_REQUIRED  // the work may have had its effect: check the system of record, then settle the key
}
