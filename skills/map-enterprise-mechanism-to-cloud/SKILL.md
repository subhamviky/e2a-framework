---
name: map-enterprise-mechanism-to-cloud
description: Map a mechanism of an established enterprise runtime (background jobs, asynchronous calls, scheduling, locks, work packages, capacity, diagnostics, controlled delivery) to its cloud-native counterpart, and say exactly where the correspondence stops. Use when migrating or designing a workload that depends on such mechanisms, or when someone assumes a cloud service gives the same guarantees. Produces a mapping, the guarantee gaps and the evidence needed. Advisory only.
---

# Map an enterprise mechanism to the cloud

## When to use
- Moving or designing a workload that relied on background jobs, asynchronous remote calls, named queues, lock services, work packages or a fixed pool of workers.
- Someone says "the broker is just a queue" or "the scheduler works like the old one."
- Reviewing a migration plan for guarantees that were implicit in the old runtime.

## When not to use
- Choosing a model or provider, or comparing prices.
- Designing replay safety in detail: use `design-replay-safe-execution`.
- Making claims about measured scale. This skill makes none.

## Procedure
1. **Describe the old mechanism by its responsibility, not its product name:** what it guaranteed (once-only after commit, order within a name, serialized access, a fixed number of workers, a trail of what ran). Use generic terms and public concepts only.
2. **List what the old runtime did for you that was never written down:** retry and tracking of failed calls, ordering by queue name, a lock service, restart of unfinished work, a single place for logs. These are the gaps a migration usually misses.
3. **Pick the cloud realization per responsibility** (scheduler, broker with dead-letter queue, job runner, row lock with version check, claim or lease, structured logs with a correlation id). Several mechanisms may be needed for one old one.
4. **State where the correspondence stops, first.** Examples: a broker orders only within a key and only when enabled, and a retry can reorder; one commit stops at the service boundary, so across services the outcome is recovered or reconciled; capacity is elastic, billed and has cold starts; batch size, instance concurrency and replicas are separate dials that interact; a scheduler is an external caller with its own identity and retries.
5. **Move the guarantees into your own design** where the platform does not give them: an application ordering rule, a durable claim per item, an outbox, a lease, a reconciliation path.
6. **Tag every row with evidence:** implemented (code, tests or deployed configuration exist), designed (documented or adapter-tested, not exercised end to end) or concept (nothing built). Do not present a concept as an implementation.
7. **Name the evidence that is missing,** especially load and scale: "no load test, so no throughput claim."

## Boundaries
- Responsibilities correspond; products do not. Never write that a cloud service is equivalent to an enterprise-runtime component.
- This skill describes mechanisms from public documentation and general engineering knowledge. It does not describe any employer's systems, code or practices.
- Advice only. It changes no configuration and promises no measured performance.

## References
- [Operational engineering mapping](../../reference/mapping-tables.md#operational-engineering-mapping)
- [Production engineering transferability](../../docs/architecture-journey/04-production-engineering-transferability.md)
- [Invariants across runtimes](../../docs/architecture-journey/01-invariants-across-runtimes.md)
- [Failure and recovery model](../../README.md#14-failure-and-recovery-model)
- [Multi-cloud architecture](../../README.md#16-multi-cloud-architecture)

## Evidence
Proposed skill behavior (unvalidated). The mapping, the tags and the worked reasoning are in the documents above, and several rows are implemented in the reference applications; an initial activation check on one host and model has been run (see [the evaluation](../EVALUATION.md)), but the quality of the advice has not been validated.

Example prompts that should activate it: "We run nightly jobs in parallel work packages today. What do we need in the cloud?"; "Can I rely on the queue to keep these calls in order?" Prompts that should not: "Which region is cheapest?"; "Write the Terraform for a bucket."
