---
name: apply-nfr-first-sequence
description: Plan a build so that non-functional requirements are architecture inputs with an enforcement point and evidence, established before business logic. Use when starting a service or agent, retrofitting controls onto one, or reviewing a plan that leaves reliability, security, observability, cost or recovery until the end. Produces the NFR list, where each is enforced, the evidence for each and the build order. Advisory only.
---

# Apply the NFR-first sequence

## When to use
- Starting a new service or agent, and deciding what to build before business logic.
- A system exists without observability, resilience or governance, and someone wants to add them.
- Reviewing a plan that treats reliability, security or cost as a final task.

## When not to use
- A small, low-risk prototype where heavy controls are not justified. The sequence is a reference method, not a requirement for every system.
- Generating code from a request: use `architecture-to-implementation` (in A2C).
- Choosing technology: do that after the requirements.

## Procedure
1. **List the NFRs that matter for this system:** availability, latency, security, reliability, auditability, cost, AI quality and recovery. Drop those the risk does not justify, and say so.
2. **For each NFR, name three things:** the enforcement point (where in the design it is checked or made true), the evidence (what would show it holds, with a measurable target where one applies) and the owner.
3. **Order the build by dependency, not by feature.** Scaffold and conventions, then reproducible infrastructure, then observability, then the delivery pipeline with its gates, then the NFR controls (retry, circuit breaking, policy, cost control, recovery), and business logic last.
4. **Make each phase leave something checkable:** a plan that validates, a dashboard that shows a metric, a pipeline that fails a bad build, a test that proves a retry is bounded.
5. **Treat a presence check as weaker than a behaviour test.** A scan that finds a retry construct shows it exists, not that it is safe; require a test that shows the behaviour (a non-idempotent action is never retried, for example).
6. **Decide what is inherited and what is written.** Controls that every service needs (the claim, the retry rule, identity at ingress) should come from the shared base and be verified by conformance, not rewritten and hoped for.
7. **Record what is out of scope** and what evidence is still missing, such as load tests, so no claim outruns its evidence.

## Boundaries
- The sequence prescribes an order of establishing controls. It does not prove that any control is correct; tests, conformance and gates do.
- Do not apply the full sequence to a flow whose risk does not justify it. Simple systems should stay simple.
- Advice only. It builds nothing and sets no targets on its own.

## References
- [NFR-first development sequence](../../README.md#7-nfr-first-development-sequence)
- [NFR-first methodology](../../reference/nfr-first-sequence.md)
- [Evaluation, observability and cost](../../README.md#15-evaluation-observability-and-cost)
- [Failure and recovery model](../../README.md#14-failure-and-recovery-model)
- [The calibration principle](../../reference/calibration-principle.md), for matching control weight to risk

## Evidence
Proposed skill behavior (unvalidated). The sequence is documented, and the reference applications were built in this order with the controls verified in CI; an initial activation check on one host and model has been run (see [the evaluation](../EVALUATION.md)), but the quality of the advice has not been validated.

Example prompts that should activate it: "Plan this new service so reliability and security aren't left to the end."; "We have no metrics or retry limits yet. Where do we start?" Prompts that should not: "Write the business rules for pricing."; "Rename this module."
