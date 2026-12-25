package com.subhamviky.e2a.cqrs;

/**
 * Request-scoped execution context (E2A propagation fields), passed explicitly
 * to every command and query instead of living on long-lived beans. Every request needs a
 * tenant and every command an idempotency key; {@link BaseOrchestrator#execute} refuses it otherwise.
 */
public record CommandContext(String tenantId, String idempotencyKey, String correlationId) {
}
