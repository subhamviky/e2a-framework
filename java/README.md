# e2a-java — the E2A runtime for Java

Design: design note D-01 (o2c-platform-hub, `roadmap/design/`). Released with E2A's tag, at E2A's version (`1.2.2` first; the current one is `1.28.0`; some tags in between kept an older number, see [ADR 0011](../docs/engineering/adr/0011-e2a-java-is-versioned-equal-e2a-tag.md)).

| Module | What it gives you |
|---|---|
| `e2a-core` | `RequestContext`, `Deadline`, `PhysicalOutcome`; `IdempotencyStore` (+ `InMemoryIdempotencyStore`); `ToolService` with `ReadAccess` / `ModifyAccess`; governance `Stage`s (`CapacityStage`, `FirewallStage`, `ApprovalStage`) and `Governance`; `LlmService` (+ `SimulatedLlmService`); `BaseAgent` with the v1.2 lifecycle; `BaseWorkflow` with `Steps` / `Step` / `Route` and one claim per request |
| `e2a-cqrs` | The Deterministic CQRS profile: `BaseOrchestrator`, `BaseCommandService`, `BaseQueryService` |
| `e2a-identity` | Identity at ingress (v1.8.0): `VerifiedClaims` (Container Apps' `X-MS-CLIENT-PRINCIPAL`), `ClaimMapIdentityResolver` with the Python rules (trusted issuers, tenant map, service callers granted tenants as `tenant:<id>` roles), `requireRoles`, `IdentityAtIngress` configured by the same `E2A_IDENTITY_*` variables |
| `e2a-spring-jpa` | `JpaIdempotencyStore` on the `idempotency_record` table (`com/subhamviky/e2a/jpa/schema.sql`), auto-configured for Spring Boot 3.5 |
| `e2a-test` | `AgentContract`, a JUnit 5 kit for the guarantees every agent keeps |

## The agent lifecycle

`BaseAgent.run(state, ctx, config)` is `final`:

```text
screen stages → prepare(io_read) → decide stages → applyPolicy → buildMessages (null = no model step)
→ model → evaluateOutput ≥ min_confidence, else fallback → act(io_modify) → confirm → state.outcome
```

Effects happen only in `act`, through `io_modify` (material tools, always with a key), after an
accepted evaluation and before the deadline. `run` never throws on a hook error: a refusal goes to
`state.refusal`, an error to `state.errors`. Entry points are `final` and hooks `protected`, so the
compiler enforces what `e2a.conformance` checks in Python (R1, R2).

An agent with a model step implements `evaluateOutput` and `fallback`. If one of them is missing, the run
ends with an error that names it, before the model is called (v1.28.0).

## One posting per request

A workflow takes one key before its first `materialStep()` and settles it on what the material calls did:

| What happened | Status of the run | A repeat gets |
|---|---|---|
| Posted, all steps done | `COMPLETED` | `REPLAYED` |
| Posted, then a later step failed | `FAILED`, outcome `COMMITTED` | `REPLAYED`, outcome `COMMITTED` |
| Not known, for example a timeout | `RECOVERY_REQUIRED` | `RECOVERY_REQUIRED`, until the key is settled |
| The ledger refused it (`NOT_COMMITTED`) | `COMPLETED`, outcome `NOT_COMMITTED` | `REPLAYED`, outcome `NOT_COMMITTED` |
| Nothing posted: refused, failed or too late | `REFUSED`, `FAILED` | A new run |
| The process died | None | `IN_PROGRESS`, then `RECOVERY_REQUIRED` after the lease |

**Tenant and key (v1.23.0).** `BaseOrchestrator.execute` answers 400 to a request without a tenant and to a command without an `Idempotency-Key`. A tenant (40 characters) or key (100) that does not fit into `idempotency_record` is named in the error.

To settle a key, look in the ledger. Then call `store.complete(tenant, key, status, body)` if the posting is there, or `store.fail(tenant, key)` if it is not.

**Approvals.** `ApprovalStage` pauses the step. When a second person has agreed, run the same request again with the same key and their decision:

```java
RequestContext approved = ctx.withApproval(new Approval("post", "ravi", "asha"));   // step, approver, requester
workflow.execute(request, approved, config);
```

Build the `Approval` from the decision your service has stored for this request, never from the request body. Put a step that needs an approval before the first posting: there is no `resume()` yet, so a pause after a posting ends in `RECOVERY_REQUIRED`.

The step that posts after an approval must not call a model: `buildMessages` returns `null`. Otherwise the model chooses what is posted after the decision. Python refuses such a step since v1.26.0; this library does not yet.

**The tool policy (v1.24.0).** Where `Governance` has a tool policy, it has to name every agent that uses a tool, by the exact `name()` of the agent. An agent that it does not name gets no tool. An empty policy limits nobody.

**The firewall (v1.28.0).** `FirewallStage` searches every text of the state for its patterns, nested ones too: an email body, a line of an order, a record. The maximum length still applies only to `fields`. If a field may contain such a sentence on purpose, for example a policy text of your own, trust it by name; a dot goes one level down:

```java
new FirewallStage(patterns, 4000, List.of("text"), List.of("policy_text", "mail.signature"));
```

Maps, collections, arrays and records are searched field by field, any other object as its `toString()`. A class without a `toString()` cannot be searched: pass its content as a map or a record. If `toString()` fails, the request is refused, unless the field is trusted. Not searched: numbers outside `fields`, single-word identifiers such as `tenant_id`, the runtime's `steps` and `refusal`, and the `response` and `errors` that an earlier agent of the same run wrote.

**The lease.** `e2a.idempotency.lease` (Spring, default `PT5M`) says how long a claim may stay in progress. Keep it longer than your slowest command.

## Using it

There is no package registry: build it from E2A's tag in your CI, before your own build.

```yaml
- uses: actions/checkout@v6
  with:
    repository: subhamviky/e2a-framework
    ref: v1.28.0
    path: .e2a
- run: mvn -B -q -f .e2a/java/pom.xml install -DskipTests
```

```xml
<dependency>
    <groupId>com.subhamviky.e2a</groupId>
    <artifactId>e2a-core</artifactId>   <!-- or e2a-cqrs, e2a-identity, e2a-spring-jpa; e2a-test with <scope>test</scope> -->
    <version>1.28.0</version>
</dependency>
```

Not in this release: `resume()` and checkpoints, RAG ports, the inference gateway's own concerns
(quota, caching, DLP). A Java service calls a gateway through `LlmService`.
