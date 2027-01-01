# Engineering constitution

The principles every E2A-based application inherits. This page is an **index**: each principle states the rule in one line, points to where the framework explains it, and names the mechanism that enforces it and the tests that exercise it. It adds no rule that is not already in the framework documents, and it lists no principle that nothing enforces (see [Not adopted](#not-adopted)).

An application references this page, pins the E2A version it was built on, and may add principles of its own for its domain (for example, a ledger's invariants in its design document). It must not weaken a principle here. Changing one is a decision for a person, recorded in a decision record.

How code is written (state through parameters, types, names, spec first) is in the [coding standard](coding-standard.md). It is a standard, not a principle: no test in this repository enforces it, so it adds no row below.

Links to code and tests use `path#symbol`. `tests/test_constitution.py` fails when a file or symbol named here no longer exists. That shows the link is alive, not that the test is sufficient; reviewers still judge that.

| ID | Principle | Explained in | Enforced by | Exercised by |
|---|---|---|---|---|
| C-1 | **Controls live in the framework's lifecycle, not in each application.** One governed public entry point owns the sequence; applications specialise through bounded hooks and do not override or bypass it. | [README Section 4.1, Section 4.3](../README.md#4-architectural-principles) | `reference/e2a/conformance.py#R1`, `reference/e2a/conformance.py#R2` | `tests/test_conformance.py#test_r1_r2_and_d1_fail_r3_never_fails_and_lenient_only_reports` |
| C-2 | **Non-functional requirements come first and need evidence before release.** A release gate runs the stages and fails on a secret, a failing test or a non-conforming class. | [README Section 4.2](../README.md#4-architectural-principles), [Section 7](../README.md#7-nfr-first-development-sequence) | `reference/e2a/release.py#class ProjectReleaseGate` | `tests/test_release_gate.py#test_a_secret_fails_the_first_stage`, `tests/test_release_gate.py#test_a_failing_test_fails_the_gate_and_skip_tests_skips_it` |
| C-3 | **Execution context is explicit and belongs to one request.** It is passed to each step, is frozen, and is not stored on long-lived agent instances. | [README Section 4.4](../README.md#4-architectural-principles) | `reference/e2a/context.py#class RequestContext` | `tests/test_contract.py#test_the_context_is_frozen_and_kept_out_of_the_state` |
| C-4 | **Domain code depends on ports, not on a provider.** Providers are replaceable realisations of stable contracts. | [README Section 4.5](../README.md#4-architectural-principles) | `reference/e2a/port_contract.py`, `reference/e2a/ports.py` | `tests/test_neutrality.py#test_no_vendor_sdk_imports`, `tests/test_neutrality.py#test_no_branching_on_a_vendor_name`, `tests/test_port_contract.py` |
| C-5 | **A material effect is confirmed deterministically.** Reasoning, tool choice and a successful call are not evidence that the business outcome happened; the system of record confirms it. | [README Section 4.6](../README.md#4-architectural-principles), [calibration principle](../reference/calibration-principle.md) | `reference/e2a/agents.py#def _confirm` | `tests/test_contract.py#test_a_transport_failure_of_a_material_call_is_unknown_and_parks_the_claim` |
| C-6 | **Material effects are idempotent.** A replay returns the stored result; a claim is taken atomically before the effect. | [calibration principle](../reference/calibration-principle.md), [README Section 14](../README.md#14-failure-and-recovery-model) | `reference/e2a/ports.py#class BaseIdempotencyStore` | `tests/test_port_contract.py` |
| C-7 | **An unknown outcome is reconciled before it is retried.** A transport failure of a material call is not retried blindly. | [README Section 14](../README.md#14-failure-and-recovery-model) | `reference/e2a/messaging.py#_confirm_physical_outcome` | `tests/test_contract.py#test_a_transport_failure_of_a_material_call_is_unknown_and_parks_the_claim`, `tests/test_v151.py#test_deterministic_auth_and_unknown_failures_are_not_retried` |
| C-8 | **A model's output never bypasses deterministic authorization.** Screening, the agent policy, the tool allow-list and approvals run in the framework, outside the model. | [README Section 9](../README.md#9-deterministic-vs-probabilistic-responsibilities) | `reference/e2a/stages.py` | `tests/test_governance_stages.py#test_the_gate_and_the_agent_policy_both_run_and_pii_never_reaches_the_model`, `tests/test_governance_stages.py#test_approval_pauses_the_workflow`, `tests/test_contract.py#test_allowed_tools_limit_what_an_agent_can_reach` |
| C-9 | **Tenant and caller identity come from verified claims.** Not from the request body and not from a model; a service acts only for the tenants it is granted. | [README Section 4.4](../README.md#4-architectural-principles) | `reference/e2a/identity.py` | `tests/test_v170.py#test_the_tenant_comes_from_verified_claims_through_the_claim_map`, `tests/test_v180.py#test_a_service_is_refused_a_tenant_it_is_not_granted_or_none` |

## Not adopted

Two candidate principles were considered and left out because this repository has no mechanism that enforces them, and the constitution lists only what is enforced.

- **All material decisions are auditable.** Observability and audit fields exist, but no check fails when a material decision is not recorded. Candidate for a future conformance rule.
- **Model-provider choice must not weaken business invariants.** C-4 (neutrality of the code) and C-8 (authorization outside the model) cover part of it. No test swaps providers and re-runs the application's invariants.

## How an application uses this page

1. Link to it from the application's `AGENTS.md` and name the E2A version.
2. Keep application-specific invariants in the application's design document, with their own IDs, and link them to code and tests as the settlement and reconciliation repositories do.
3. Propose a change to a principle here, as its own change, with the enforcement and test it needs.
