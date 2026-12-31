# Python adaptive contracts and compatibility

V1.12.0 introduced opt-in contracts to E2A. The fixed agent and workflow paths remain the defaults. E2A v1.13.0 adds optional Firestore history in the adapters distribution. Applications select their own endpoints and provider transports. The core wheel has no new runtime dependency.

## Compatibility and rollout

| Consumer | Released pins |
|---|---|
| Current Python core | E2A framework tag `v1.29.0`, with adapters `1.17.0` from the same tag. |
| Current pair with orchestration or managed providers | E2A framework tag `v1.28.0`, optional orchestration `v0.6.1` and managed providers `v0.8.0`. Both pin that core tag, and so does managed providers `v0.7.0`, which has no Grok profiles. No release of theirs pins `v1.29.0` yet, so a project that installs either stays on `v1.28.0`. `converse()` of orchestration needs core `v1.27.0` or newer for `run_turn()`. |
| The pairs before | `v1.27.0` with orchestration `v0.6.0` and managed providers `v0.6.1`; `v1.25.0` with orchestration `v0.5.4` and managed providers `v0.6.0`; `v1.23.0` with orchestration `v0.5.3` and managed providers `v0.5.0`. No release of theirs pins `v1.24.0` or `v1.26.0`. |
| Managed providers, earlier pairs | `v0.2.7` pins the core and adapter Git sources at `v1.18.0`. The adapter package version at that tag remains `1.13.0`. Its Gemini extra CI installs orchestration `v0.4.1`. `v0.2.6` with orchestration `v0.3.1` remains the pair for E2A `v1.16.0`. |
| Finance assistant (checked at the `v1.27.0` adoption) | E2A `v1.27.0`, orchestration `v0.6.0` and optional managed providers `v0.6.1`. It composes through `bindings_from_profile`. |
| Order-to-cash, reconciliation and the settlement audit (checked at the `v1.18.0` adoption) | E2A `v1.18.0` and optional managed providers `v0.2.7`. Order-to-cash and the audit assistant re-export `PagedIndex`. Reconciliation uses `build_profile_llm` only. |
| A2C | Pins its own E2A tag (`v1.28.0` in A2C `v1.21.0`). |
| Java and DSA | The Java packages on the `v1.18.0` tag remain `1.11.0`; `v1.21.0` releases them again as `1.21.0`, `v1.24.0` to `v1.27.0` have them as `1.24.0`, `v1.28.0` as `1.28.0`, equal to the tag again, and the current release as `1.29.0`. DSA pins were not part of this adoption. Python adaptive features carry no Java parity claim. |

`PagedIndex` and `build_profile_llm` are the public additions at `v1.18.0` ([ADR 0013](engineering/adr/0013-share-paged-index-and-profile-bootstrap-by-composition.md)):

```python
from e2a import PagedIndex, build_profile_llm

index = PagedIndex(store, "approvals:acme")
index.append("APR-1")
service = build_profile_llm(None, make_simulated)
```

`store` is a `BaseTransactionalStore`. `make_simulated` returns a fresh simulated service. `None` reads `provider_profile`.

Verify the actual consumer lock and run clean installation, emulator tests where applicable, and strict conformance before changing its pins.

Roll back by disabling the consumer opt-in and restoring its previous release pins. Preserve existing claims, approvals, conversation data and recorded outcomes. Resolve unknown writes through readback under the original key.

## Migrate one read at a time

Existing synchronous hooks keep calling `io_read.call`. Inside a coroutine use the same access object with `await io_read.acall`. Both use the shared bridge. A synchronous call on that loop fails immediately. Cancellation propagates. Treat a cancelled material operation as potentially committed and reconcile before retrying.

```python
async def read_line(io_read, identity, line_id, can_read):
    scoped = io_read.scoped(
        allowed={'line'},
        authorize=lambda ctx, name, args: (
            ctx.tenant_id == identity.tenant_id
            and set(args) == {'line_id'}
            and can_read(identity, args['line_id'])
        ),
    )
    return await scoped.acall('line', {'line_id': line_id})
```

Bind the verified identity at ingress. Only expose the scoped operation to an adaptive wrapper. Enforce record permissions before every access, including retrieval and follow-ups. Project, bound and redact the result before model use. Use opaque references for sensitive inputs because the existing trajectory records scalar arguments. Keep credentials in trusted service bindings. Material tools stay outside the loop. Only a governed workflow can use `ModifyAccess.acall` with an idempotency key.

## Dispatch and budgets

```python
from e2a import IntentRouter, RouteBinding, RouteDecision, TurnBudget

def registry(can_view, view):
    binding = RouteBinding('direct', 'read', {'line_id': str},
                           lambda who, a: can_view(who, a['line_id']), view)
    return IntentRouter({'view_line': binding}, rules=lambda text: None)

def lookup(router, identity, line_id, grants):
    request = RouteDecision('view_line', {'line_id': line_id}, 'direct')
    return router.dispatch(router.route('', explicit=request), identity, allowed=grants)
```

Applications bind handlers and derive grants from trusted policy. Rules may return a decision, a clarification, or None to allow an optional classifier. Only an explicit adaptive binding may investigate. Check application-specific argument semantics in the authorization predicate. A material binding must target the governed workflow entry point. Confidence carries no authorization. Starting in v1.17.0, every binding in a classifier-enabled router requires a positive `min_confidence` at construction. See [versioned routing](capability-declarations.md#versioned-intent-routing) for async dispatch and turn budgets. A classifier score below the threshold, missing, or invalid
yields clarification. Trusted exact rules and explicit routing decisions may omit
confidence. The router normalizes those resolved decisions before dispatch.
Dispatch independently refuses unscored or low-scoring decisions for configured
routes. Rule-only routers may omit the threshold.

Share one `TurnBudget(config, deadline=ctx.deadline)` across planning, tool use and evaluated synthesis. Before each call use `with budget.reserve('model', depth=1, tokens=512, cost_micros=2500) as deadline` and propagate the yielded deadline. The caller supplies the actual nesting depth and conservative input-plus-output and price ceilings. Reject missing bounds. Use zero cost only for known free calls. Reservations remain charged on cancellation and failure. A `'dispatch'` reservation (v1.23.0) is for an outer call whose handler reserves its own calls: it checks deadline, depth, tokens and cost, but counts no call and takes no slot. Report actual usage separately. Do not hold a model permit around another model call. E2A retains ownership of transport retries and admission.

| Config key | Default per turn |
|---|---:|
| adaptive_model_calls | 4 |
| adaptive_tool_calls | 8 |
| adaptive_tokens | 8192 |
| adaptive_cost_micros | 100000 millionths of the configured billing currency |
| adaptive_seconds | 30 |
| adaptive_concurrency | 1 |
| adaptive_delegation_calls | 8 |
| adaptive_depth | 6 |

These are provisional opt-in defaults. Resolve through the normal override, config, environment, profile and default order. The environment names are uppercase versions of the keys. The runtime must bind a price source and enforce the bounds it reserves.

## History and approval

Use `InMemoryConversationStore(retention_seconds=ttl, redact=policy_redactor)` for offline use. A trusted provisioner chooses unique IDs and an explicit participant set containing the owner. Never reuse deleted IDs. The owner may delete with an expected version. Expiry is absolute from creation. Reads and writes purge expired entries. Call `purge_expired()` on a timer for idle stores. The reference ACL is fixed. Check current entitlement at ingress and revoke access there. Use only opaque authorized evidence and workflow identifiers. Redaction applies to message text, and since v1.27.0 to every text and number of a stored turn. Reject credentials and sensitive reference fields before storage.

Load the authorized snapshot and call `compare_and_append(identity, conversation_id, snapshot.version, message)` with a stable message ID. A conflict requires a fresh authorized read. The application must serialize whole turns or reserve them before dispatch; `run_turn()` (v1.27.0) does this. A message append does not commit a workflow. Retain the turn-to-claim association outside chat, recover partial failures by querying that claim, and never replan on approval resume. Check an adapter with `e2a.port_contract.check_conversation_store(make)` where make accepts a clock.

Compute `operation_digest` from the verified requester, registered operation, authoritative revision and complete sourced arguments. Use canonical minor units and include currency. Store the digest in a trusted immutable approval checkpoint. A digest alone grants no authority. Enforce entitlement through the existing workflow. Require independent approval and quorum where the operation policy calls for them. On resume call `verify_approval` with the original requester and a trusted current-state and per-source permission predicate. Reject changes, stale observations and missing authorization. Future observations are rejected by default. From E2A v1.16.1, trusted verifier code can pass `future_skew_seconds` from 0 to 5 for measured clock skew. The setting applies only to future observation timestamps. The maximum age, digest, current-state predicate and authorization still apply. Condition the actual write on the same revision. Keep the existing stable effect key and physical readback. Neither conversation history nor a model response confirms a write.

### A chat turn around a workflow

Since v1.27.0. The offline example is [`reference/billing_chat.py`](../reference/billing_chat.py).

```python
from e2a import TurnAnswer, run_turn

def work(history, key):                       # history: the earlier turns, without this question
    state = workflow.execute({"tenant_id": who.tenant_id, "user_id": who.subject, "query": question,
                              "conversation_history": history}, config, idempotency_key=key)
    return TurnAnswer.from_state(state)       # links the checkpoint when the workflow waits for an approval

result = run_turn(store, who, conversation_id, turn_id, question, work, config=config)
```

- **`turn_id`** comes from the client: new for each question, the same for a retry. A retry gets `REPEATED` with the stored entry, or `UNRESOLVED` while no result is stored. In both cases nothing runs.
- **The agent** puts `state.get("conversation_history", [])` between its system message and the question. A step that runs after an approval does not get the history.
- **The window** is `memory_window_turns` (default 10). A turn is kept or dropped whole. `context_budget` still applies after it.
- **What is stored:** the question, tool calls with results, and the answer, redacted by the store. The store refuses a call without its result. It does not keep pictures, documents or `provider_data`.
- **Access:** pass `visible=` to check again that the reader may see the evidence of an earlier turn.
- **A workflow reference is what was true then.** Ask the checkpoint store for the present state before you answer a question about it.
- **A process that stopped** leaves its turn open, and the conversation refuses new turns. Check what the workflow did under `turn_key(...)`, then call `abandon_turn()`.

If you must not keep chat text, do not use `run_turn()` with dialogue: return `TurnAnswer(..., remember=False)`. Only the references stay.

### How long an approval waits

Set `approval_ttl_seconds` (v1.27.0). A later decision gets `APPROVAL_EXPIRED`, and nothing runs. Without it, a request waits without limit, as before. Pass `reason` in the decision to store why.

## Prepared response evaluation

The Python core v1.14.0 release adds `PreparedResponse` for trusted
read-only subclasses of `BaseAgent`. A subclass may return the marker from
`_build_messages` after a governed, bounded preparation step produced the
text and accounted for its inference usage. Only text and a refusal flag
are accepted. The lifecycle runs the normal evaluation, fallback and egress
redaction with no additional inference or token charge. A refused or expired
result goes directly to fallback. Agents with custom action or confirmation
hooks must use the existing path.

This is an additive core contract. Existing message lists still use inference
and `None` still selects deterministic execution. Orchestration v0.2.0 exposes opt-in reuse and tests grounding, refusal handling
and redaction with offline fixtures. Keep the default synthesis path for
consumers that have not validated reuse.

See the [adaptive orchestration roadmap](adaptive-orchestration-roadmap.md) for the original phase gates and how they map to released behavior.
