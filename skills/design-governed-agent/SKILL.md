---
name: design-governed-agent
description: Design or review an LLM agent or workflow so that the model proposes and deterministic code authorizes, executes and confirms. Use when someone is designing, extending or reviewing an agent, tool, workflow or approval path in an E2A-based or similar system. Produces a responsibility map, contracts, governance stages and failure paths. Advisory only.
---

# Design a governed agent

## When to use
- Designing a new agent, workflow or tool, or reviewing one that can change business state.
- Asked "what should the model decide and what must code decide?"
- Reviewing a change that adds a tool, an approval step, a retry or a fallback.

## When not to use
- Choosing a model or provider: use the provider and capability documents instead.
- Making an API idempotent or replay-safe: use `design-replay-safe-execution`.
- Running an investigation or taking an action in a live system. This skill designs and reviews; it does not act.

## Procedure
1. **State the objective and list every material effect** (anything that changes a system of record, moves money, notifies someone, or cannot be undone).
2. **Separate four responsibilities for each effect:** propose, authorize, execute, confirm. The model may propose. Authorization, execution and confirmation belong to deterministic code. See the table in README section 9.
3. **Define the typed state and the request context** (correlation id, tenant, identity, idempotency context, policy context). Context travels explicitly with the request; it is not stored on a long-lived agent object.
4. **Define tool permissions:** an allow-list per role, input schemas, and a typed result for each tool (success, refused, failed, unknown). A transport such as REST or MCP does not replace authorization or schema validation.
5. **Put approval where a human must decide,** and say who may decide. The proposer must not be the approver. Approval is a state transition in code, not a sentence in a prompt. The model proposes before the approval; the step that acts after it calls no model.
6. **Choose the governance stages** that run around the model call (input checks, policy, output evaluation, confirmation). Use the public lifecycle entry point and the protected extension hooks; do not reimplement the lifecycle.
7. **Write the failure paths** with the failure-class table in README section 14: invalid input fails fast, policy violation fails closed, transient failure retries with a bound, an uncertain side effect is parked as unknown and reconciled, never blindly retried.
8. **Name the evidence** that would show each control works: a test, a conformance check, an evaluation case, a recorded run. Mark each control as implemented, designed or concept.

## Boundaries
- This skill produces a design or a review. It grants no permissions, and a prompt instruction is not a control.
- Do not accept a design where the model calls a write path directly, where approval is checked only in text, or where success is declared from the model's own output.
- Do not copy policy thresholds or limits into the design; reference the policy that owns them.
- Controls that must hold (authorization, tenant isolation, approval, ledger rules) are verified by tests in the executable code, not by this skill.

## References
- [E2A README: principles](../../README.md), sections 4, 8, 9, 13 and 14
- [Deterministic versus probabilistic responsibilities](../../README.md#9-deterministic-vs-probabilistic-responsibilities)
- [Failure and recovery model](../../README.md#14-failure-and-recovery-model)
- [Framework design document](../../docs/design/core/E2A_FRAMEWORK_DESIGN.md)
- [Invariants across runtimes](../../docs/architecture-journey/01-invariants-across-runtimes.md)
- [From deterministic to probabilistic](../../docs/architecture-journey/02-deterministic-to-probabilistic.md)

## Evidence
Proposed skill behavior (unvalidated). The guidance rests on documented E2A design and on code and tests in this repository; an initial activation check on one host and model has been run (see [the evaluation](../EVALUATION.md)), but the quality of the advice has not been validated.

Example prompts that should activate it: "Review this agent design: can the model post a refund directly?"; "Where should approval live in this workflow?" Prompts that should not: "Which model is cheapest?"; "Write the SQL for this report."
