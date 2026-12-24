package com.subhamviky.e2a.jpa;

import java.time.Instant;
import java.util.Collection;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Modifying;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;

public interface IdempotencyRecordRepository extends JpaRepository<IdempotencyRecord, IdempotencyRecord.Key> {

    /**
     * Changes the status in one conditional statement; returns 1 for the caller that changed it, 0
     * for every other one. Reading the status and writing it later would let two callers win.
     */
    @Modifying(flushAutomatically = true, clearAutomatically = true)
    @Query("update IdempotencyRecord r set r.status = :to, r.updatedAt = :now "
            + "where r.tenantId = :tenant and r.idempotencyKey = :key and r.status in :from")
    int move(@Param("tenant") String tenant, @Param("key") String key,
             @Param("from") Collection<IdempotencyRecord.Status> from, @Param("to") IdempotencyRecord.Status to,
             @Param("now") Instant now);
}
