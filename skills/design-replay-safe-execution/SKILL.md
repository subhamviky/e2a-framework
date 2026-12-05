---
name: design-replay-safe-execution
description: Design or review a retriable operation or asynchronous consumer so that repeats, redeliveries and crashes produce one business effect. Use when someone is designing an API, command, queue consumer or background job that changes state and may be called more than once. Produces the invariant, the controls needed and a failure matrix. Advisory only.
---

# Design replay-safe execution

## When to use
- A request, event or job can arrive more than once (client retry, broker redelivery, scheduler overlap, crash and restart).
- Designing a command that changes a system of record, an outbox, a consumer or a recovery path.
- Reviewing a retry, timeout or compensation decision.

## When not to use
- Read-only queries and idempotent-by-nature lookups.
- Designing the agent's authority and approval structure: use `design-governed-agent`.
- Capacity planning or throughput claims. This skill makes no performance claims.

## Procedure
1. **Name the business effect and its identity.** What exactly must happen once? Decide the idempotency key from the business meaning (calibration question 1 in the calibration principle), scoped by tenant. Decide what makes two requests "the same request" (a fingerprint of the payload) and what a same-key, different-payload call means: a typed conflict, not a silent second effect.
2. **Choose only the controls the risk needs** (calibration questions 2 and 3). The calibration principle explains why a low-risk flow may need only simple deduplication, and a high-exposure flow needs business-layer controls.
3. **Make the claim atomic.** Moving from "not seen" to "in progress" must be one conditional write. A duplicate caller must not run the action because it saw no result before another caller committed ownership. The claim states are: claimed, in progress, replay of a stored result, conflict, recovery required, failed final.
4. **Commit the effect and record the intent to publish together.** An outbox stores the event in the same transaction as the change. A relay publishes it at least once; consumers must tolerate repeats. Delivery is at-least-once. The effect can be made effectively-once; do not promise exactly-once delivery.
5. **Handle concurrency explicitly.** Use a conditional update or version check where two writers can race; use a lease for long work so a stale owner cannot complete after a takeover.
6. **Classify failures and decide retries.** Retry only calls marked idempotent, only for retryable errors, within a budget. A timeout after a possible commit is an unknown outcome: park it, read the system of record to confirm, and replay with the original key. Never retry an unknown outcome with a new key.
7. **Read back material effects** from the system of record before declaring success.
8. **Write the failure matrix:** duplicate delivery, same key with different payload, crash between effect and publish, stale claim, unknown outcome, poison message, dependency down. For each, state the expected behaviour and the test that shows it.

## Boundaries
- This skill designs and reviews; it does not replay, retry or post anything.
- Do not claim exactly-once delivery, universal ordering, or equivalent guarantees across providers. A broker orders only within an ordering key and only where enabled.
- A skill cannot establish a transaction guarantee. Claims, locks, ledger rules and transactions are enforced and tested in code.
- Do not copy limits, intervals or retry counts from a specific system; refer to its configuration.

## References
- [Failure and recovery model](../../README.md#14-failure-and-recovery-model)
- [Deterministic CQRS profile](../../README.md#10-deterministic-cqrs-profile) and [financial integrity](../../README.md#11-financial-integrity--correct-by-design)
- [The calibration principle](../../reference/calibration-principle.md)
- [CQRS design document](../../docs/design/cqrs/E2A_CQRS_DESIGN.md)
- [Production engineering transferability](../../docs/architecture-journey/04-production-engineering-transferability.md)
- Idempotency store contract and claim states: `BaseIdempotencyStore` in [`reference/e2a/ports.py`](../../reference/e2a/ports.py); consumer: `IdempotentConsumer` in [`reference/e2a/messaging.py`](../../reference/e2a/messaging.py)

## Evidence
Proposed skill behavior (unvalidated). The guidance rests on documented E2A design, on the port contract suite and concurrency smoke tests in this repository, and on drills recorded in the reference applications; an initial activation check on one host and model has been run (see [the evaluation](../EVALUATION.md)), but the quality of the advice has not been validated.

Example prompts that should activate it: "This consumer got the same message twice and posted twice. How should I design it?"; "Is it safe to retry this payment call after a timeout?" Prompts that should not: "Explain what an agent is."; "Tune this query."
