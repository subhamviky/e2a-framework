---
name: design-base-class-contract
description: Design or review a base class and its subclasses so the base owns the lifecycle and invariants and subclasses fill in bounded hooks. Use when someone defines a shared base class, adds an extension point, or is deciding what belongs in inheritance versus the subclass versus composition. Produces the public entry points, the protected hooks, the rules subclasses must not break, and the checks that enforce them. Advisory only.
---

# Design the base-class contract

## When to use
- Defining a new base class, or reviewing one, where several subclasses will share a lifecycle.
- Adding a hook, a public method or an override point to an existing base.
- Deciding whether behaviour should live in the base, in a subclass, or in a collaborator passed in.

## When not to use
- Deciding whether to abstract at all: use `decide-abstraction-boundary` first.
- Deciding which values are configuration: use `design-config-driven-behavior`.
- Designing what an agent may do and who approves it: use `design-governed-agent`.

## Procedure
1. **Write down the invariants the base must protect,** from the abstraction decision: the things that must happen in every subclass, in order, every time (validation, policy, idempotency, confirmation, telemetry).
2. **Give the base one public lifecycle entry point per capability.** Callers go through it, and it owns the sequencing and the cross-cutting behaviour. A second public method is allowed only when it is a distinct capability with its own caller and guarantees, not a shortcut around a hook.
3. **Expose variation as protected hooks,** one per step the subclass legitimately decides. Name what each hook receives and what it must return, and offer only what that step needs (a read-only step gets no write handle). Make a hook's result a typed outcome, not free text.
4. **Keep the framework's own methods closed.** A subclass must not override a public lifecycle method or a framework-private one, and code outside a class must not call that class's protected hooks. These are the rules that make the lifecycle trustworthy.
5. **Prefer explicit context over instance state.** Pass the request context (correlation id, tenant, identity, idempotency context) through the call; do not store it on a long-lived object.
6. **Choose inheritance, composition or configuration per piece.** Inherit for a lifecycle that must stay identical. Compose (pass a collaborator or port) for behaviour that varies and can be swapped. Configure for values, not for logic.
7. **Plan evolution.** Refuse the old hook signature at class-definition time rather than at run time, name the replacement, and keep a deprecation window that ends in removal.
8. **Add the enforcement.** A conformance check that fails the build when a rule is broken, and a contract test every subclass runs. Documentation and prompts do not enforce anything.

## Boundaries
- A hook's contract is a promise only if code checks it. Do not describe a convention as a guarantee.
- Do not let a subclass reach the model, a tool or a write path by a route the lifecycle does not govern.
- This skill designs and reviews. It changes no code, and a base class is correct only when its subclasses' tests and the conformance check pass.

## References
- [Governed entry point and the core runtime contracts](../../README.md#8-core-runtime-contracts) and [one governed public lifecycle entry point](../../README.md#43-one-governed-public-lifecycle-entry-point)
- [Explicit, request-scoped execution context](../../README.md#44-explicit-request-scoped-execution-context)
- The conformance rules (R1 to R3, D1): [`reference/e2a/conformance.py`](../../reference/e2a/conformance.py)
- Hook parameters and the old-signature refusal: [`reference/e2a/_contract.py`](../../reference/e2a/_contract.py) and the lifecycle in [`reference/e2a/agents.py`](../../reference/e2a/agents.py)
- [Framework design document](../../docs/design/core/E2A_FRAMEWORK_DESIGN.md)
- [Invariants across runtimes](../../docs/architecture-journey/01-invariants-across-runtimes.md)

## Evidence
Proposed skill behavior (unvalidated). The guidance rests on E2A's documented lifecycle and on the conformance kit and contract tests in this repository, which enforce the rules; an initial activation check on one host and model has been run (see [the evaluation](../EVALUATION.md)), but the quality of the advice has not been validated.

Example prompts that should activate it: "Which parts of this agent base class should subclasses be allowed to override?"; "Is it OK to add a public helper on the subclass?" Prompts that should not: "Should we extract this into a library?"; "What timeout should we use?"
