# 1. Invariants across runtimes

> **Claim.** Each runtime generation changes *who provides* an architectural responsibility and *what can go wrong* with it. It does not remove the responsibility. This document lists the responsibilities that E2A treats as invariants, how each runtime provides them, what changes fundamentally, and where the correspondence stops.

Read it with the caveat from the E2A README: this is **architectural correspondence, not technology identity**.

## 1. The mapping, with the two columns that matter

The first four columns say where a responsibility lives. The last two are the point of the document.

| Responsibility | Managed enterprise stack (SAP, public concepts) | Cloud-native service | Agentic runtime (E2A) | What stays invariant | What changes fundamentally |
|---|---|---|---|---|---|
| Domain data and ownership | CDS view entity; business object (RAP, BOPF) | Entity or DTO within a bounded context | Typed state and records behind a port | One owner for each fact; callers do not reach into storage | Ownership is no longer enforced by one runtime: you draw and defend the boundary yourself |
| Contract of an operation | Behavior definition; BOPF node and action definition | Interface, OpenAPI or JSON Schema | `Base*` classes, tool contracts, port contract kit | The operation's inputs, outputs and failures are declared before they are implemented | The contract must also be machine-readable to a model, and versioned across independently deployed services |
| Callable operation | RAP action; BOPF action | Command handler, transactional method | Governed tool or command | A mutation is an explicit, named, checkable operation | The caller may be a model that chose the operation; selection is no longer deterministic |
| Rules that gate a change | Validation | Domain validation, policy | Deterministic action gate, governance stages | Invalid state is refused before it is saved | The input may be adversarial text, and the check runs outside the model |
| Derived state | Determination | Domain logic, event handler | Workflow state transition | Derived values come from rules, not from the caller | Derivation can be asynchronous and eventually consistent across services |
| Transaction handling | Interaction phase and save phase, one commit (the ABAP update task) | Database transaction, outbox, saga | Claim, then act, then confirm with typed outcomes | Either the state change is recorded or it is not, and a retry cannot post twice | There is no single commit across services: consistency becomes an explicit protocol |
| Authorization | Authorization objects, access control | Service identity, scopes, tenant | Identity at ingress, per-tenant policy | Every request carries who is asking and what they may do | Identity must be carried across service and model hops, and agents act on behalf of a person |
| Extension and reuse | Class interfaces, abstract classes, BAdI-style enhancement points | Ports and adapters, abstract services | Template-method `Base*` classes with protected hooks | A framework fixes the lifecycle; the application fills in the domain parts | The framework must be checkable (conformance) because nothing forces a subclass to behave |
| Observability and audit | Application log, change documents | Logs, metrics, traces | Correlation id, structured answer log, SLOs | After the fact, you can tell who did what and why | The trail must cross process boundaries and include model inputs and outputs |
| Deployment and change | Transport | Container image, Terraform, CI | Generated delivery workflow, canary and rollback | A change reaches production the same reviewed way every time | Rollback is now per service and per revision, and must be automatic |

## 2. Where the correspondence stops

These are the places a naive translation goes wrong. Each is a design decision in E2A.

1. **A business object is not a service boundary.** A BOPF or RAP business object groups nodes that are saved together under one commit. A cloud-native service boundary is set by deployment, ownership and failure isolation. The two often differ. E2A does not derive services from objects.
2. **A determination is not an event.** A determination runs inside the same save, so it either happens with the change or not at all. An event handler runs later, can run twice, and can fail on its own. Moving derived state to events means choosing idempotency and replay rules that the original did not need. That is why E2A's consumer is an idempotent, resumable consumer (`IdempotentConsumer`) and not a listener.
3. **A validation is not a model check.** A validation refuses a state change using rules. Asking a model whether a change is safe is a different, probabilistic activity. E2A keeps the validation deterministic and lets the model only propose (see document 2).
4. **One commit becomes a protocol.** The managed stack gives one commit for a business object. Across services there is none, so atomicity is rebuilt from a durable claim (so a retry does not repeat), a transactional outbox (so an event is sent if and only if the state change is stored) and compensation (so a half-finished sequence can be undone or reconciled). These are patterns to apply with care, not features that come with the platform.
5. **The framework no longer enforces the lifecycle.** A managed runtime calls your code at fixed points. A library is called by your code, so a subclass can bypass it. E2A answers with strict conformance checks (R1 to R3) that fail a build, and with generated contract tests for the retry and idempotency behaviour (A2C ADR 0009).

## 3. The invariants, with the evidence

Each row names an invariant, the E2A piece that carries it, a test or run that exercises it, and what the evidence does not show. All of it runs on synthetic data.

| Invariant | Carried by (E2A) | Exercised by | Not shown |
|---|---|---|---|
| A replayed or concurrent request has one effect | `BaseIdempotencyStore` claims (and the generated `run_idempotent` helper) | [assistant `test_approval_recovery.py`](https://github.com/subhamviky/enterprise-finance-genai-assistant/blob/main/genai-assistant-service/tests/test_approval_recovery.py) (restart, two instances deciding at once, approvals that expire); [reconciliation `test_line_claims.py`](https://github.com/subhamviky/payment-reconciliation-engine/blob/main/reconciliation-service/tests/test_line_claims.py) (a line matched just before a crash is not matched twice); settlement's crashed-request replay test | Behaviour under a real broker's redelivery storm at scale |
| A retry never repeats non-idempotent work | `call_with_resilience(idempotent=...)` and `is_retryable` (A2C v1.7.0) | Generated `tests/test_nfr_contract.py` in every generated Python service | Java services have no generated suite yet |
| An event is published if and only if the state change is stored | Transactional outbox, `BrokerOutboxSweeper` | O2C order-event and recovery tests; settlement outbox tests | Exactly-once delivery: consumers are idempotent because delivery is at least once |
| A rule refuses a bad change before any mutation | Governance stages; deterministic policy | [assistant `test_safety.py`](https://github.com/subhamviky/enterprise-finance-genai-assistant/blob/main/genai-assistant-service/tests/test_safety.py): injected text is refused or never acts, a proposal above the limit is never offered, invented identifiers are dropped | A determined human attacker; the tests are a regression net, not a proof |
| A failed dependency leaves nothing half-posted | Claims plus compensation and reconciliation | The failure matrix in CI, and the real-cloud drills (ledger VM stopped, Pub/Sub paused, a deliberately broken release) with measured recovery in the [platform-leverage document](https://github.com/subhamviky/enterprise-finance-genai-assistant/blob/main/docs/engineering/product/platform-leverage.md) | Each drill is a single run, not a distribution |
| Who did what is recoverable | Correlation id; identity at ingress; change records | Trace checks and the engineering records (post-incident reviews, ADRs) | Tamper-evident audit storage |

## 4. How to use this when reading the code

- Start from a responsibility in the table, find the `Base*` class that carries it, then open the test named in section 3.
- When a mapping surprises you, section 2 usually explains why the code is shaped the way it is.
- When a claim sounds too strong, the last column of section 3 is what the evidence does not cover.
