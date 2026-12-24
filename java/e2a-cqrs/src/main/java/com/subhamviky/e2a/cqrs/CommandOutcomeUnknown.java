package com.subhamviky.e2a.cqrs;

/**
 * A command failed after its business logic had returned, so the change may be saved although its
 * event may be missing. The key must not be freed: {@link BaseOrchestrator} marks it for recovery
 * and throws the cause.
 */
public class CommandOutcomeUnknown extends RuntimeException {

    private final transient RuntimeException failure;

    public CommandOutcomeUnknown(RuntimeException failure) {
        super("the command may have been saved: " + failure, failure);
        this.failure = failure;
    }

    RuntimeException failure() {
        return failure;
    }
}
