# Changelog

All notable changes to the E2A framework documents and reference code.

## v1.30.0 • Hooks require `agent_log`

`e2a-framework` 1.30.0. `e2a-java` stays at 1.29.0 and `e2a-adapters` stays at 1.17.0 (neither changed).

- **Removed: the `messages` alias of the hook output log.** Hooks (`_prepare`, `_apply_policy`, `_evaluate_output`, `_fallback`, `_act`, `_confirm`, `_handle_error` on an agent, and `_handle_error` on a workflow) must declare `agent_log`; declaring `messages` now fails with `TypeError` instead of warning ([ADR 0017](docs/engineering/adr/0017-the-hooks-output-log-is-agent-log.md)). **To upgrade:** rename `messages` to `agent_log` in every hook signature and `super()` call. `_build_messages` and `_dispatch_upstream_call(messages, …)` keep `messages`.
- **The coding standard names two convention profiles, `e2a-default` and `custom`.** Names follow Python and Java style. A2C removes `prefix-style` in `v1.25.0`. No code change in this package.
- **`docs/coding-standard.md` names `a2c-framework` `v1.24.0`** as the release that ships the checker in `aidlc-verify`. No code change in this package.

## v1.29.0 • The hooks' output log is `agent_log`, and a build records its coding convention

`e2a-framework` 1.29.0 and e2a-java 1.29.0 (its code did not change). `e2a-adapters` stays at 1.17.0.

- **Agent hooks name the output log `agent_log` (31 December 2026).** `messages` also means the prompt sent to a model. `_prepare`, `_apply_policy`, `_evaluate_output`, `_fallback`, `_act`, `_confirm` and `_handle_error` of an agent, and `_handle_error` of a workflow, are offered `agent_log`. **To upgrade:** rename the parameter. A hook that still says `messages` receives the log and raises a `DeprecationWarning` until the next minor release, which removes the old name. The prompt that `_build_messages` returns and `_dispatch_upstream_call(messages, …)` receives keeps its name, and so do governance stages ([ADR 0017](docs/engineering/adr/0017-the-hooks-output-log-is-agent-log.md)).
- **An AI-DLC result says which coding convention applied.** `AIDLCPipelineResult.coding_convention` is read from the scaffolded project's record (`.a2c/scaffold.json`, A2C `v1.23.0`), or `{'profile': 'none'}`.
- **A written coding standard (31 December 2026).** [docs/coding-standard.md](docs/coding-standard.md) states how code is written in the family: spec first, request data through parameters, complete types, one naming convention, and the format of `coding_convention.toml`. It is linked from the constitution and recorded in [ADR 0016](docs/engineering/adr/0016-request-data-travels-as-state-with-one-naming.md). The repository has a root `AGENTS.md`. The code did not change.
- **The neutrality tests know Grok.** Neither the core nor the adapters may import `xai_sdk`, and the core may not compare a value with `grok`, `xai` or `spacexsi`. The code of both packages did not change.

## v1.28.0 • Every text is screened, parsed output is masked, and a model call is counted once

`e2a-framework` 1.28.0 and e2a-java 1.28.0. `e2a-adapters` stays at 1.17.0: its code did not change. **Several checks are stricter, and some reports will show lower numbers. Read "To upgrade" first.**

**Security**

- **The classifier reads every text of a request (E2A-088). Behaviour change.** `ManagedGuardrailStage` sent only `query`. Now it sends every text of the state, nested ones and the chat history too, as `FirewallStage` does since v1.24.0. Name exceptions with the new setting `guardrail_trusted_fields` (`GUARDRAIL_TRUSTED_FIELDS`). Masked text still replaces only the fields in `guardrail_fields`. Each different text is one call of the classifier; texts without a letter are not sent. If the classifier wants to mask another field, the log says so (`guardrail_not_masked`). The text `"false"` no longer switches `guardrail_fail_open` on.
- **Java: the firewall reads every text too (E2A-086). Behaviour change.** `FirewallStage` searched only the fields it was given. Name exceptions with the new fourth argument `trustedFields`. The maximum length still applies only to `fields`. An object that cannot be read as text is refused, unless its field is trusted.
- **Parsed output is masked (E2A-091). Behaviour change.** The data-loss filter masked `text` but not `structured_output`. Now it masks the texts in it, nested ones too, and in `schema_errors`. Field names and numbers stay. The masked value is checked against the schema again; if masking broke it, `structured_output_valid` is `False`.
- **A masked value reaches no material tool (E2A-091). Behaviour change.** A call with `[REDACTED_BY_E2A_DLP]` in its payload is not sent. Its outcome is `NOT_COMMITTED`, its status `MASKED_PAYLOAD`.
- **The stages on the way out mask it too (E2A-098). Behaviour change.** `RedactionStage` and `ManagedGuardrailEgressStage` changed only `text`. By default they now also cover `structured_output` and `schema_errors`. The classifier is asked once for each different text. With `fields=('text',)` they work as before.
- **The tenant quota of the CQRS profile is enforced (E2A-097). Behaviour change.** `max_requests_per_window` in the config was dropped before the check, so nobody was ever limited. Now a request is refused when `state['cumulative_requests_in_window']` has reached it. Your edge counts the requests; the framework does not. A count that is negative or no number is refused too; a missing one passes with a warning. A refused command can be sent again. Without the setting nothing changes.
- **New: `gateway_user()` (E2A-090).** A gateway tool with `require_user` was always refused inside a governed workflow, because the user's token had no way in. Now: `with gateway_user(token, tenant_id='acme'): workflow.execute(...)`. Only a tool that declares `sends_user_token = True` gets the token, and only for that tenant. It is in no state, setting, log, span, checkpoint, claim or trajectory. Without it the tool refuses, as before. Do not open the block around a `yield`.

**Model calls**

- **A call that another model answered is counted once (E2A-085). Behaviour change.** With `model_routes`, tokens and cost were recorded twice, and `cost_usd` had the price of the first model. Now there is one record, with the model that answered, its price, and `e2a.fallback_from`.
- **Every finished stream is recorded (E2A-093). Behaviour change.** A failed or refused stream gets one record, as a failed normal call does. A finished one without a closing result gets one with estimated tokens (`e2a.usage.estimated`). A stream that its reader closes gets none.
- **A semantic cache hit costs an agent no tokens (E2A-096). Behaviour change.** The result of a hit has no `usage` and no `cost_usd` any more, and `metadata.tokens_used` is 0.
- **Java: a missing hook is named before the model is called (E2A-087). Behaviour change.** An agent with a model step needs `evaluateOutput` and `fallback`. Without one of them the run failed after the model was paid for, or only on the first low score.

**Release gate, build pipeline and test store**

- **The text `"false"` does not open the release gate. Behaviour change.** `release_gate_allow_missing_evals` as text (`"false"`, `"no"`, `"0"`) counted as true. Now it means what it says, and an unknown word fails the run with an error that names the setting. A pipeline can decide this for each stage with the new hook `_allows_missing_evals()`.

- **A refused claim is not retryable (E2A-094). Behaviour change.** `REJECTED_CONFLICT`, `FAILED_FINAL` and `RECOVERY_REQUIRED` now say `retryable: False`: the same request gets the same answer again, after `RECOVERY_REQUIRED` until somebody settles the claim. The project's claim is still released when the clean-up leaves files.
- **New: `files_may_remain` (E2A-099).** The result of a failed build and the dead-letter entry of its clean-up name what the build wrote and no hook deleted. The default clean-up deletes nothing.
- **The secret scan of Phase C reads only the files of the build (E2A-095). Behaviour change.** It read `src` of the folder that the service runs in. Now it reads what Phase A and A2C report. The project folder is read without `.venv`, `venv`, `node_modules`, `.git`, `target` and `__pycache__` at its top. Linked folders are not followed. What was not read for that reason, or a scan that found no file, is a warning in the log. `secret_scan_paths: []` still turns the scan off; other values have no effect in this pipeline.
- **`InMemoryTransactionalStore` keeps rows per table (E2A-089). Behaviour change.** It ignored `table_or_collection_name`. Without a name the table is `default`, as in the cloud adapters.

**Documents (E2A-092)**

- The playbook promised a latency limit and a log entry of `retrieve()`. Neither exists.
- The list of settings now says "not read by core" where that is so, for example for `approved_agents`, `approved_tools` and `max_tokens`. These settings alone protect nothing; use `tool_policy`, `allowed_tools` and `max_token_budget`.
- The design documents were read against the code and corrected.

**To upgrade:**

1. With a `ManagedGuardrailStage`: expect more calls of the classifier. Put long texts of your own, such as policies, into `guardrail_trusted_fields`.
2. Java: if a field may contain such sentences on purpose, trust it by name: `new FirewallStage(patterns, maxLength, fields, List.of("policy_text"))`. Implement `fallback` in every agent that calls a model.
3. Reports with `model_routes` show fewer tokens and less cost, because they were counted twice. Alerts on failed model calls now see failed streams, and token reports now see all finished ones.
4. Look for tools that post a value from the model's answer, such as a 16-digit reference: the data-loss filter can take it for a card number, and the call is then refused. Take such values from your system of record. This also stops a message tool whose text contains a masked value.
5. Code that reads `usage` or `cost_usd` from a cache hit: both can be missing.
6. CQRS: look for `max_requests_per_window` in your config. It works from now on. Check that the value fits, and that your edge sets `cumulative_requests_in_window` and overwrites what a client sends.
7. With `ManagedGuardrailEgressStage` and parsed output: expect more calls of the classifier.
8. e2a-java has the number of the tag again, so it goes from 1.24.0 to 1.28.0.
9. Tests with `InMemoryTransactionalStore`: read a row with the same `table_or_collection_name` that wrote it.

Nothing of this was tried in a real cloud account. The tests use in-memory stand-ins.

Tests: `tests/test_v1280.py`; Java: `FirewallStageTest`, `ModelHooksTest`.

## v1.27.0 • Chats with memory, and approvals that end

`e2a-framework` 1.27.0 and `e2a-adapters` 1.17.0. e2a-java stays at 1.24.0. Existing code runs unchanged: everything here is new or off by default.

- **New: `run_turn()`.** It runs one chat turn around a workflow at most once, across instances too. It reserves the turn in the `ConversationStore` before any model call, passes the workflow an idempotency key, and stores the result. A retry gets `REPEATED` or `UNRESOLVED`, and nothing runs. `abandon_turn()` frees a conversation whose process stopped.
- **New: a store entry can hold a whole turn** (`ConversationMessage.turn`): the question, the tool calls with their results, and the answer. The store refuses a call without its result, and redacts every text and number, tool arguments included.
- **New: `SlidingWindowMemory`,** the first implementation of `BaseMemoryManager`. One setting, `memory_window_turns` (default 10). It drops whole turns only.
- **New: `approval_ttl_seconds`.** A paused request that is decided too late is refused with `APPROVAL_EXPIRED`, and nothing runs. Without the setting nothing changes. It covers `BaseWorkflow` and the CQRS `BaseOrchestrator`.
- **New: a reason for a decision.** `resume(..., {'approved': False, 'decided_by': ..., 'reason': ...})` stores it. A rejected state has it as `decision_reason`.
- **New: rule R4 in `e2a.conformance`,** a note that never fails: a material step while no checked file names `ApprovalStage`.
- **New: `reference/billing_chat.py`,** an offline chat with memory and an approval.
- **Adapters:** all checkpoint stores keep the reason. The Firestore conversation store keeps whole turns, up to 256 KiB. Its entries without a turn are stored byte for byte as before.

**To upgrade:**

1. A conversation store of your own must call `e2a.conversation.clean_turn(message.turn, redact)` and store `turn` and `status`. Check it with `e2a.port_contract.check_conversation_turns`.
2. A checkpoint store of your own must store `decision_reason`, which `decide()` gets as a keyword. Check it with `check_checkpoint_reason`.
3. `decision_reason` in an incoming request is removed, like `approved_by`. `conversation_history` is not part of the request's fingerprint and is not saved in a checkpoint.
4. Upgrade every instance before you use `run_turn()` with Firestore: adapters 1.16.0 read an entry without its turn.

See the [chat guide](docs/adaptive-compatibility.md#a-chat-turn-around-a-workflow) and [ADR 0015](docs/engineering/adr/0015-a-chat-turn-is-reserved-and-stored-whole.md).

Tests: `tests/test_v1270.py`, `adapters/tests/test_v1170.py`.

## v1.26.0 • An approval covers what the approver saw

`e2a-framework` 1.26.0. `e2a-adapters` stays at 1.16.0 and e2a-java at 1.24.0: their code did not change. **Two checks are stricter. Read "To upgrade" first.**

- **A model cannot choose what is posted after the approval. Behaviour change.** The approval stage pauses a step before its model call, and `resume()` runs that step from its start. So an agent with a model step and `_act()` asked for the amount after the decision, and posted an amount that nobody had approved. Such a run is now refused before the model is called: code `MODEL_AFTER_APPROVAL`, not retryable, nothing posted. Without an approval nothing changes.
- **New: `act_uses_model_output` on `BaseAgent`** (default `True`). Set it to `False` when `_act()` takes nothing from the model's answer, for example when the model only words the confirmation.
- **The context budget keeps a tool call and its results together. Behaviour change.** It could keep a result and drop its call, or keep one of two results. Providers refuse such a conversation. When the newest tool result and its call do not fit, the answer is now `NFRViolationError`.
- **The arguments of a tool call count as input. Behaviour change.** A call with 4,000 characters of arguments was estimated at 4 tokens. This also makes the quota estimate higher for such calls.

**To upgrade:**

1. Look for an agent that needs an approval, calls a model and has `_act()`. Split it: one step proposes, a later step without a model posts. A checkpoint of the old agent that still waits cannot be used: reject it and send the request again.
2. If you keep long tool conversations close to `context_budget`, raise it, or expect older turns to leave earlier.

**Java still has the first gap.** An agent that runs with an `Approval` and has a model step can still act on the new answer, and the library does not refuse it. Keep the model out of the step that posts.

Tests: `tests/test_v1260.py`.

## v1.25.0 • Rights inside a tenant, late events, and streams that say how they ended

`e2a-framework` 1.25.0. `e2a-adapters` stays at 1.16.0 and e2a-java at 1.24.0: their code did not change. New abilities are optional, and existing subclasses keep working. **Three things that were ignored before are now errors. Read "To upgrade" first.**

**Retrieval**

- **A filter is a part of the search (E2A-065). Behaviour change.** `retrieve(filter={'department': 'hr'})` was accepted and ignored: all passages of the tenant came back. Now the index gets a typed `SearchFilter`. An index, or a pipeline with its own search, that does not declare `supports_filter` refuses with `FilterNotSupported`. An unknown argument of `retrieve()` raises a `TypeError`.
- **A late event does not replace a newer document (E2A-064).** A document may carry a `change_number` from its source system. An index that declares `supports_change_numbers` ignores older events and keeps a marker after a deletion. `ingest()` reports them in the new `ignored_keys`. Without a number nothing changes.
- **An index can say which embedding model filled it (EMP-039).** Another model is then refused. An index without an entry gives a warning.
- **A reranker chooses from 20 passages, not from 5 (EMP-043). Behaviour change with a bound reranker.** The new setting is `rag_candidates`. The number of results stays the same.
- **New:** `InMemoryVectorIndex` as the reference, `e2a.port_contract.check_vector_index` to test an index, and `standard_hit()` for the citation fields `source`, `page` and `version`.

**Model calls and tools**

- **A stream is retried until its first piece is shown (E2A-063). Behaviour change.** After that, never. The circuit breaker now counts streams (a running one does not hold up the trial call after an outage), and the deadline bounds the wait for each piece.
- **A stream can end with its result (E2A-063).** `process_inference_stream(include_result=True)` yields one dict at the end, with tool calls, stop reason, usage and cost. Without the option callers get only text, as before.
- **The circuit breaker no longer gets stuck.** When the one trial call after an outage was cancelled or throttled, every later call was refused.
- **Cached tokens have their own price (EMP-025). Behaviour change.** `model_price_table` takes `cache_write_per_mtok`. A missing cache price is now the input price; it was zero. `Usage.total_tokens` includes cached tokens.
- **Spans (EMP-050).** `BaseObservability.span()` is called around each agent run, model call and tool call. It does nothing until an engine implements it.
- **MCP tool errors (E2A-019). Behaviour change.** `BaseMCPServer` now reports `isError: true` when a tool omits `physical_success` or returns anything other than `True` for it. Exceptions are logged on the server. For material tools, a rejection before sending is `NOT_COMMITTED`. If the request may have been sent, the outcome is `UNKNOWN` and needs reconciliation before retrying.
- **New setting `mcp_client_protocol_version`** for the gateway tools of managed providers (EMP-045).

**Evaluation and documentation**

- **A critical case must pass (E2A-073).** One case that failed with "tenant leak" disappeared in an average of 0.9. A case with `"critical": true` must pass in every trial, else the release gate fails. A gate with its own `_run_rag_eval` sets `evidence['failed_cases']` (an empty list when all passed), else each marked case counts as failed. The report lists each case that did not pass.
- **Every public class and method has a description (E2A-080),** so an editor shows help. A test keeps it so.

Nothing of this was tried in a real cloud account. The tests use in-memory stand-ins.

**To upgrade:**

1. Search your code for `retrieve(` calls with extra arguments. If a hook of your own reads one, make it a parameter of that hook or name it in `retrieve_options`. Remove the others.
2. Did a call pass a filter? It had no effect until now. Check what those users could see. Then store the field with each chunk, and use an index that supports filters.
3. With a bound reranker: set `rag_candidates` to 5 to keep the old number of candidates. The reranker service may bill by the number of passages.
4. Add `cache_read_per_mtok` and `cache_write_per_mtok` to your price table, or cached tokens cost the input price.
5. A stream may now raise `CircuitOpenError`, and it may call your adapter's `_dispatch_upstream_stream` again before the first piece. Set `llm_max_retries` to 0 to turn the retry off.
6. A client of your MCP server that read `isError: false` for a result without `physical_success` now gets `true`: return `physical_success: True` from tools that worked.
7. Mark the evaluation cases that must never fail with `"critical": true`, and set `eval_trials` to 3 or more for a real model.
8. Use orchestration `v0.5.4` and managed providers `v0.6.0` with this version.

Tests: `tests/test_v1250.py` and `tests/test_docstrings.py`, with a test for each issue.

## v1.24.0 • Every field is read, and a wrong number does not pass

`e2a-framework` 1.24.0, `e2a-adapters` 1.16.0 and e2a-java 1.24.0. **Some checks are stricter. Read "To upgrade" first.**

**Requests and tools**

- **The firewall reads every text field (E2A-014). Behaviour change.** `FirewallStage` searched only the question for injected instructions. Now it searches every text of the state, nested ones too, such as an email body. Name exceptions with the new setting `trusted_fields`. Masking and `max_chars` still apply only to `fields`, so an IBAN in another field reaches the posting unchanged.
- **Java: an agent that the tool policy does not name gets no tool (E2A-082). Behaviour change.** A misspelled name switched the limit off. Python has worked this way since v1.22.0.
- **A missing hook is named before the model is called (E2A-079). Behaviour change.** An agent with a model step needs `_evaluate_output` and `_fallback`. Without one of them the run failed after the model was paid for, or only on the first low score. Agents without a model step need neither.

**Evaluation**

- **A required phrase counts as whole words (E2A-072). Behaviour change.** `contains` found `60.00` in `1060.00`. `exact` now tells `1.5%` from `1/5` and `+60` from `60`. A forbidden phrase is still found inside a longer word.
- **New check `amounts` (E2A-072).** It compares numbers as decimals: `1,060.00` equals `1060.00`. The point is the decimal sign.
- **A score of `NaN` never passes (E2A-074).** The release gate went on when the evaluation had measured nothing. It now fails and names `NaN`. The `grounded` check and `LLMOnlyAgent` had the same fault.
- **`total_tokens` counts each model call once (E2A-075).** Calls outside a `BaseAgent` were missing, and in a workflow the running total was added at each step. `tokens_used` in `agent_run_complete` is now the agent's own number.

**Stores and queues (adapters)**

- **Two tenants never share a record (E2A-061). Behaviour change for names that contain `#`.** Such a tenant or table could get the stored result of another one. These names now have their own key form on DynamoDB, Firestore and Cosmos DB. All other keys stay the same. An old record of such a name is answered `RECOVERY_REQUIRED`; it is not shown, and nothing runs again. The new check is `e2a.port_contract.check_idempotency_tenants`.
- **SQS FIFO queues and all AWS partitions (E2A-071).** Give `message_group_id`, and if needed `message_deduplication_id`, as attributes. The dead letters of `orders.fifo` are in `orders-dlq.fifo`. A topic address such as `arn:aws-us-gov:sns:...` is recognised.

**To upgrade:**

1. If a field may contain such sentences on purpose, for example a policy text of your own, name it in `FirewallStage(trusted_fields=[...])`. Text that an earlier step read, such as a document, is searched too.
2. Java: list every agent that uses a tool in the tool policy. A generated service already does.
3. Implement `_fallback` in every agent that calls a model.
4. Run your evaluation cases once. A `contains` phrase that was only a part of a word or number (`refund` in `refunds`, `60.00` in `60.00EUR`) no longer counts. Use `amounts` for money.
5. Do you have tenant or table names that contain `#`? Stop the old version before you start the new one, and read "Names that contain #" in `adapters/README.md`.
6. An idempotency store of your own: run `check_idempotency_tenants` on it.
7. With orchestration `v0.5.3` or managed providers `v0.5.0`, stay on core `v1.23.0` until they pin this one.

Tests: `tests/test_v1240.py`, `adapters/tests/test_v1160.py` and `CoreContractTest`, with a test for each issue.

## v1.23.0 • What was not done is not reported as done

`e2a-framework` 1.23.0, `e2a-adapters` 1.15.0 and e2a-java 1.23.0. **Some defaults change. Read "To upgrade" first.**

**Release gate and AI-DLC**

- **A project without evaluation or attack cases does not pass the release gate (E2A-015, #92). Behaviour change.** Without `evals/golden.json` or `evals/redteam.json` the status is `INCOMPLETE`, the exit code is 1, nothing is deployed, and `rag_eval_score` is empty. A new project that has no cases yet opts out with `release_gate_allow_missing_evals` (`E2A_RELEASE_GATE_ALLOW_MISSING_EVALS=true`, or `--allow-missing-evals`).
- **AI-DLC builds nothing without a static pipeline that checks the project (E2A-016, #93). Behaviour change.** The security, test and structure checks of `AIDLCStaticPipeline` returned True without doing anything. They now have to be implemented; otherwise the build is `REJECTED_INVALID` before it starts.
- **The default clean-up says what it did not do (E2A-017, #94).** It reported `scaffold_deleted` and `git_branch_reverted` without deleting anything. Now it reports `..._not_implemented`, and an orphaned base class is not marked as deleted.
- **A build that can never pass is not sent again (E2A-062, #134).** `retryable` is `False` when G2C or P0 answers `critic_threshold_not_met`, `failed_final`, `conflict` or `recovery_required`. A corrected request can still build.

**Approvals and tools**

- **One approval task per request (E2A-013, #91).** The same request, sent again while it waits, gets the same `checkpoint_id`, also when both arrive together. After a decision, a new pause is a new task. The same holds for CQRS commands. `BaseCheckpointStore.save()` now creates and never replaces, and returns whether it stored. A store of your own declares this with `save_if_absent = True`; until then it works as before. The new check is `e2a.port_contract.check_checkpoint_repeat`.
- **A material tool is sent once (E2A-024, #100). Behaviour change.** After a timeout it was sent up to three more times with the same key. Set `honours_idempotency_key = True` on a tool whose receiving system recognises a repeated key, and it is retried as before.
- **An open circuit refuses new work (E2A-008, #88).** `CapacityStage` never saw it.
- **The MCP server speaks the protocol's own form (E2A-018, #95). Behaviour change.** `tools/list` returns `{"tools": [...]}`, not a bare list. `initialize`, `ping` and notifications are answered, so a standard client can connect. For a notification, `serve()` returns `{}`: send 202 without a body.
- **A capability handler can reserve its own calls (E2A-025, #70).** `CapabilityReadTool(..., reserve_leaf=False)` takes no concurrency slot and counts no tool call; it still checks deadline, depth and cost.

**Settings and data**

- **A misspelled key in a profile is named when the profile is loaded (E2A-020, #97).** It is a warning, not an error. Register your own keys first.
- **Retrieval without an embedding model fails clearly (E2A-022, #98). Behaviour change.** The question became the vector `[0.0]`. Now there is no vector: an index that declares `keyword_search = True` is searched by keyword, and any other raises a `ValueError` that names `embedding_model`.
- **Email addresses in model output can be masked (E2A-021).** Set `dlp_mask_email` (`E2A_DLP_MASK_EMAIL=true`). It is off by default, because an address is often what the user asked for.
- **`PagedIndex.append` ends (E2A-023, #99).** It gives up after `max_attempts` (100) or at an optional `deadline`, with a `ConcurrencyConflict`.
- **A DynamoDB table is used with its own credentials (E2A-049, adapters). Behaviour change.** The adapters took only the region and the endpoint from the boto3 `Table`, and used the default credentials. A table of another account or role was therefore not the one that was used.

**Java**

- **A key that is too long is named (E2A-058, #132).** A key over 100 characters, or a tenant over 40, was answered "still in progress" each time. The store now throws an `IllegalArgumentException`, and CQRS answers 400.
- **A command needs a tenant and a key (E2A-059, #133). Behaviour change.** Commands without them shared one key. They are now refused with 400. A query needs a tenant.
- **The default cache key keeps tenants apart (E2A-060). Behaviour change.** It now holds the query service, the tenant and the id, so that a colon in a name cannot mix them up. Entries of an older version are not found and are loaded again.

**To upgrade:**

1. Add evaluation and attack cases, or set `release_gate_allow_missing_evals` for a project that has none yet.
2. AI-DLC: pass `config['static_pipeline']` with its three checks, and implement the deletions in your `AIDLCSagaCompensator`.
3. Set `honours_idempotency_key = True` on each posting tool whose target recognises repeated keys.
4. Set `embedding_model`, or `keyword_search = True` on an index that searches by keyword.
5. DynamoDB: if you pass a `Table` from an own session, check that its role may read and write the table. Items that went to the default account before are not moved.
6. Checkpoint stores of your own: make `save()` create-if-absent, then declare `save_if_absent = True`.
7. MCP: read `result['tools']`.
8. Java: if your code builds the cache key itself to remove an entry, call `generateCacheKey` instead.

Tests: `tests/test_v1230.py`, `adapters/tests/test_v1150.py`, `TenantAndKeyTest` and `JpaIdempotencyStoreTest`, with a test for each issue.

## v1.22.0 • No silent approvals, redirects or losses

Python only: `e2a-framework` 1.22.0 and `e2a-adapters` 1.14.0. e2a-java stays 1.21.0. **Most points change behaviour. Read "To upgrade" first.**

**Approvals**

- **One approval covers one posting (E2A-028).** After an approved material step, a later material step that needs an approval pauses again. Steps without an effect of their own, such as a notice, do not ask again. Mark each posting step with `material=True`.
- **Four eyes need a known requester (E2A-029).** When a request names neither `requested_by` nor `user_id`, nobody can be shown to be a second person, so `resume()` refuses the decision.
- **CQRS: no field in a command skips an approval (E2A-009).** The policy decides, in the new hook `_requires_approval`. A paused command is stored in `config['checkpoint_store']`, and the new `BaseOrchestrator.resume()` decides it once.
- **CQRS: an engine of the wrong class is refused (E2A-057).** It was skipped without a message, and with it the approval.

**Credentials, tenants and tools**

- **A request cannot choose the server that gets the service token (E2A-039).** The routed MCP agent read `mcp_server_url` and `mcp_tool_name` from the request. Both now come from the configuration, a tool service keeps its own server, and the agent's tool list applies.
- **A credential goes only to its own server (E2A-050, adapters).** `https://api.partner.example` also matched `https://api.partner.example.attacker.test`. Scheme, host, port and path are now compared one by one.
- **An agent that the tool policy does not name gets no tool (E2A-068).** A misspelled name switched the limit off.
- **The MCP server does not offer a posting tool on its own (E2A-066), and checks the arguments against the declared schema (E2A-067).** To offer such a tool, override `_authorize_material`; the call also needs a tenant and an `idempotency_key`.
- **Retrieval needs a tenant (E2A-011).** Without one, `retrieve()` raises a `ValueError`.
- **A tool without a transport is refused (E2A-010, #89).** The default `_send_request` sent nothing and reported a committed effect. For tests, use `e2a_simulated_llm.SimulatedTransport`.
- **A tool call without a router score goes to the fallback (E2A-012, #90)**, and a score in the state counts.

**Messages and claims**

- **Two workers cannot both take over one expired claim on DynamoDB (E2A-048, #126, adapters).** This needed a shared owner text, such as a correlation id.
- **A result that the store cannot hold still completes the claim (E2A-069).** The message stayed in progress and the consumer stopped, and the effect could run again later. A repeat now gets `{"result_not_stored": true}`. An error for one message no longer stops the next ones.
- **One message that is not JSON no longer sends good ones to the dead letters (E2A-047, #125, adapters).** Its body becomes `{"_raw": ...}`.
- **Outbox records that cannot be published step aside (E2A-051, #127).** After `outbox_max_attempts` (10) such a record is parked. While the broker itself fails, that also takes `outbox_park_after_seconds` (one hour). `sweep()` reports `errors` and `parked` and no longer raises for one record; its status is `FAILED` when nothing could be sent. `outbox.parked()` lists them and `outbox.unpark(id)` puts one back.
- **Service Bus: a message is settled only on the connection that delivered it (E2A-052, #128, adapters).** Otherwise another, unprocessed message could disappear.

**AI-DLC**

- **A refused request does not touch a finished project (E2A-040, #118).** Clean-up runs only when this run started to build, and deletes only its own failed work. A gate that waits for an approval gives the phase `AWAITING_APPROVAL`.
- **A failed build that is sent again is not a success (E2A-053, #129).** A2C must have finished, or replay a stored response.
- **A changed agent or prompt is not "already built" (E2A-054, #130).** The answer is `REJECTED_CONFLICT`.
- **A failed clean-up keeps the build's result (E2A-055, #131).** The project then answers `RECOVERY_REQUIRED` until a person has checked it.
- **A build has one tenant (E2A-056).** A different `tenant_id` in the context, harness or prompt is refused.

**To upgrade:**

1. Put `requested_by` (from the signed-in user) in every request that can need an approval.
2. If you use a `tool_policy`, list every agent that calls a tool, with its exact `agent_name`.
3. Give every tool its `_send_request`, and pass the tenant to `retrieve()`.
4. CQRS: bind a `checkpoint_store`, move the approval rule to `_requires_approval`, and call `resume()` instead of sending `approval_granted`.
5. End partial host names in `secret_headers` and `workload_token_scopes`: a target is now a full address, with or without a path.
6. Set an alert on `parked` in the sweep report, and on the status `FAILED`.
7. A finished AI-DLC project answers `REJECTED_CONFLICT` once more when the same request is repeated, because the stored fingerprint is an old one. Nothing is built or deleted.

Tests: `tests/test_v1220.py` and `adapters/tests/test_v1140.py`, with a test for each issue.

## v1.21.0 • One posting per request, also in Java

The rules that Python has since v1.20.x now hold in e2a-java, which is versioned `1.21.0` (it was 1.11.0). **Python is unchanged**, and `e2a-adapters` stays 1.13.1. Services on e2a-java should upgrade; the points marked "behaviour change" need a look first.

- **The key is settled on what the posting did, not on how the run ended (E2A-030, #110). Behaviour change.** A later step that failed, a failure right after the posting, or a ledger call that timed out freed the key, and the next request posted again. Now `COMMITTED` completes the key, and `UNKNOWN` stops the workflow. A repeat after `UNKNOWN` gets the new status `RECOVERY_REQUIRED` until someone has checked the ledger and settled the key with `complete()` or `fail()`.
- **An empty field or an unknown outcome text in the ledger's answer is no longer a failure (E2A-031, #111).** A field may be null. An outcome that E2A does not know is `UNKNOWN`.
- **A posting that did not happen is not reported as completed (E2A-032, #112). Behaviour change.** After a passed deadline, the status is `FAILED` and the key is free. When the ledger answers `NOT_COMMITTED`, the replay now shows that outcome.
- **Security: a request can no longer approve itself (E2A-033, #141). Behaviour change.** `approval_granted` in the request skipped the approval. The field is now removed. A real approval is an `Approval(step, approvedBy, requestedBy)` that the service passes with `RequestContext.withApproval`; it counts for the named step only, and the requester cannot be the approver. A service that set the field itself must change to this.
- **A saved CQRS command is not run again (E2A-034, #113).** An answer that is too long or cannot be written, or a cache that is down, freed the key after the save. A repeat now gets the stored status, with `{"result_not_stored": true}` when the answer could not be kept. A cache error is logged as `cache_sync_failed`. An error in `executeOutboxCommit` needs recovery, because the event may be missing; an error in `commitVersioned` stays retryable.
- **Several retries of a failed key have one winner (E2A-035, #114).** `JpaIdempotencyStore` takes such a key over with one conditional `UPDATE`.
- **An unmarked step cannot post (E2A-041, #119). Behaviour change.** Without `materialStep()`, the request held no key. The call is now refused, and the message names the step.
- **Two payments under one key are refused (E2A-042, #120). Behaviour change.** The ledger returned the first result for the second payment. Give each call its own key.
- **A failed step is failed, whatever `handleError` does (E2A-043, #121).** `state.errors` is written before the hook.
- **Results of an earlier try do not stick (E2A-044, #122)**, so a retry with the same map works.
- **A crash no longer blocks a key for ever (E2A-045, #123).** A claim that is older than its lease answers `RECOVERY_REQUIRED`. The lease is 5 minutes; set `e2a.idempotency.lease` in Spring, longer than your slowest command.
- **A fact that changed does not turn a repeat into a conflict (E2A-046, #124).** The default fingerprint is taken from the request as it came in.

**To upgrade:**

- No database change: `idempotency_record` keeps its columns and gets the status value `UNKNOWN`.
- An own `IdempotencyStore` still compiles. Implement `requireRecovery`; the default leaves the claim in progress, which also stops a second run.
- `ClaimStatus` has a new value. Code that treats every unlisted value as claimed must test for `CLAIMED`.
- Claims from before the upgrade can answer `CONFLICT` when an earlier step had added fields to the state. Nothing is posted twice.
- An approval that a workflow needs after its first posting cannot be continued in Java yet, because there is no `resume()`. Put that step before the first posting.

Tests: `OneEffectTest`, `AfterTheSaveTest`, `CoreContractTest` and `JpaIdempotencyStoreTest`.

## v1.20.2 • Nothing lost or repeated after the save

- **A saved write is no longer reported as a conflict (E2A-036, #115), in `e2a-adapters` 1.13.1.** When the answer of DynamoDB or Firestore was lost, the cloud SDK sent the same write again, and the second attempt failed its condition because the first one had worked. The store then said `CONFLICT`, and a caller that loaded the data and decided again applied a debit twice. In the same way an approval could be recorded but refused, and a claim or a lease was denied to its own owner. Every write now stores an id that is new for each call, so the store recognises its own write. This costs one extra field, and one extra read only after a failed condition. Existing data needs no change. If another writer has already replaced the row when the store looks, the answer is still `CONFLICT`. `adapters/tests/test_lost_response.py` covers rows, claims, decisions and leases.
- **A CQRS command that was stopped is not recorded as done (E2A-037, #116).** After a cancellation, `SystemExit` or `KeyboardInterrupt`, the key was completed and the next request got `REPLAYED` for work that never happened. The claim now stays in progress until its lease ends and then answers `RECOVERY_REQUIRED`, as `BaseWorkflow` does since v1.8.0.
- **A failure after the save does not run a CQRS command again (E2A-038, #117). Behaviour change.**
  - An error in `_synchronize_cache` is recorded as `cache_sync_failed` (level ERROR, so it counts in `error_count`) and the command returns its result. Set an alert on it: the old cache entry lives until its time limit.
  - An error in `_execute_outbox_commit` after a versioned save sets the outcome `UNKNOWN`. A repeat gets `RECOVERY_REQUIRED` and the key goes to the dead letters, because the event may be missing. To avoid this case, save both in one write with `put_if_version(..., outbox=[...])`.
  - `tests/test_cqrs_after_the_save.py` covers all three.

- **Documentation website:** the README, the playbooks and the design documents (Markdown and PDF) link to <https://subhamviky.github.io/e2a-docs/>.

## v1.20.1 • One effect per request, also when a step fails or a workflow waits

Two paths could release a request's key although its posting had gone through. Both are closed, and the tests in `tests/test_step_failure.py` failed before the change.

- **A step that fails after its own posting (E2A-026, #106).** The outcome was stored only after `_act` returned, so a step that posted and then raised an error looked as if nothing had happened, and the next request posted again. The outcome now comes from what `io_modify` recorded, also when `_act` or `_confirm` raises: `COMMITTED` completes the key and a repeat gets `REPLAYED`; `NOT_COMMITTED` leaves it free as before. When the calls of a failed step disagree, the outcome is `UNKNOWN` and the request waits for reconciliation. **Behaviour change:** a step that asks for an approval after its own material call now fails with a clear message, because `resume()` runs a paused step again from its start. Ask before the call, or in a later step.
- **A repeat while the workflow waits for an approval (E2A-027, #107).** A pause always freed the key. In a workflow of declared steps, when an earlier step has committed, or its outcome is unclear, the key is now held: a repeat gets `RECOVERY_REQUIRED` and starts nothing, only `resume()` continues, and a rejection completes the key so that a repeat gets `REPLAYED`. A pause before any effect frees the key as before. The checkpoint has a new field, `effect`; older checkpoints still resume. An idempotency store must accept `recover=True` in `claim()`, which the port contract already requires.

## v1.20.0 • One family version, one call for a first agent

- **`create_governed_agent` (experimental):** builds a read-only agent in one call: your code reads the facts, the model explains them, and a required check decides whether the answer is used. It returns an ordinary `BaseAgent`, so the profile, governance engine, tools and workflow connect as before. It offers no step that changes data and no tool loop. `tests/test_governed_agent.py`.
- **One pair of error classes:** `e2a_cqrs_base` defined its own `NFRViolationError` and `DehydrationInterrupt`, so `except e2a.NFRViolationError` missed the CQRS ones. Both profiles now share Core's classes. Imports from `e2a_cqrs_base` keep working.
- **`ai_dlc_pipeline` says what is missing:** it needs `a2c-framework`; without it, the import now names the package to install.
- **Release check:** CI fails when the version in `pyproject.toml` differs from `e2a.__version__`, and warns when the version has no tag.

This release also carries the fixes below, several of which change behaviour.

- **Security: a request can no longer approve itself (E2A-003). Behaviour change.** `BaseWorkflow.execute()` read `approval_granted` from its input, so a request that contained `approval_granted: true` skipped the approval pause and posted. `execute()` now removes `approval_granted`, `approved_by` and `checkpoint_id` from the request, and logs a warning for the first. Only `resume()`, which checks the decider and a stored checkpoint, can approve. A project that set the field itself must use `resume()`. `BaseAgent.run()` called directly is unchanged, and the CQRS profile has its own approval path (E2A-009).
- **CQRS governance fix (E2A-004):** `BaseOrchestrator.execute()` passed `io_config` to `enforce_governance_gate()` both by position and by name, so every command and query failed with a `TypeError` when a governance engine was attached. The gate now receives it once. `tests/test_cqrs_governance.py` covers a command, a query and a refusal. The two listings in the CQRS playbook are updated.
- **Implementation Playbook, same correction:** the `BaseAgent.run()` listing and its description passed `io_config` to the governance gate twice too. The shipped `e2a.agents` code was already right.
- **A failed step ends the workflow (E2A-001). Behaviour change.** `BaseAgent.run()` records an error in `state['failure']` and does not raise, and the step loop did not look at it: a step whose ledger read failed was recorded as `DONE` and the posting step ran anyway. Such a step is now recorded as `FAILED` and the later steps do not run. The same holds for an agent-like object that reports its failure only through `failed_keys`. A project that relied on later steps running after an error must handle that error inside the step.
- **A committed effect is never released for a retry (E2A-002).** When a posting had committed and something else in the same run failed, the claim was released and the next request with the same key posted again. The claim is now completed once the run holds a `COMMITTED` outcome, also when a later material step reports `NOT_COMMITTED`; the next request gets `REPLAYED`. A repeat therefore does not run the step that failed after the posting: put follow-up work such as a notification in the outbox or in its own workflow. An outcome that arrives with the request is not evidence. The CQRS orchestrator settles in the same order. `tests/test_step_failure.py` covers both profiles.
- **A slow CQRS command is no longer run twice (E2A-005, O-1). Behaviour change.** `BaseCommandService.mutate()` raised `NFRViolationError` when a command took longer than `max_latency`, after the command was saved. Its key was released and the next attempt ran it again. The breach is now logged as `command_latency_slo_breached` and the result is returned, as the agent profile does since v1.1.2. An alert that counted this error must use the log event. Queries still raise, and the request deadline still stops a command before it starts.
- **Security: a dead letter without a key or a tenant is no longer replayed (E2A-006). Behaviour change.** `IdempotentConsumer` sets such a message aside, but `reconcile()` skipped the claim and the ledger check for it and handed it to the business handler with an empty key or tenant. With an idempotency store, it now stays in the dead-letter queue and is reported in `unresolved` on every run, so it needs an alert and an owner. A reconciliation service without a store replays as before.
- **The routed tool agents pass the key and never send twice (E2A-007). Behaviour change.** `APIToolAgent` and `MCPToolAgent` in `multimodal_orchestrator.py` called the tool without the request's idempotency key, and a broken connection counted as an ordinary error, so a repeated request sent the call again. They now pass the key with `retries=0`, and an error while sending or reading the answer is `UNKNOWN`: the repeated request gets `RECOVERY_REQUIRED` and must be reconciled. A call refused by the circuit breaker or the bulkhead was never sent and may be tried again. Because these agents cannot tell a read from a write, an unclear read is parked as well. A project that copied this template needs the same change. `tests/test_routed_tool_agents.py` covers both agents.

## v1.19.0 • The configuration schema

- **`e2a.config_schema`** and its export, [`schema/e2a-config.schema.json`](schema/e2a-config.schema.json): E2A's settings and profile format as one machine-readable document. It holds:
  - **keys:** the 156 keys E2A and its bundled simulated model register, with type, default, environment variable, group, reader, per-class defaults, and whether each is secret or holds an object;
  - **profile:** fields, seams, binding pattern, shipped profiles, and a JSON Schema;
  - **scopes:** labels and unscopable keys;
  - **rules:** 9 that E2A refuses (each naming the code and carrying an example), 2 warnings and 2 checks of the builder's own;
  - **presets:** three ready profiles and config dicts.
- **Commands:** `python -m e2a.config_schema export FILE` writes the document; `check profile|config FILE` checks a file.
- **`tests/test_config_schema.py`** (19 tests):
  - the export is current, and read from the code;
  - every preset is accepted by the code;
  - every error rule's example is refused by the code it names;
  - the warnings match what the code does;
  - the export does not change when a project registers its own keys.
- **Two facts the tests pin down:**
  - A profile that `extends` another needs no `provider`: it inherits it.
  - A profile `config` key that is not registered is kept and never read, so a typo there is silent. The schema reports it as a warning. A config dict's typo is caught by `unknown_config_keys`.
- **Small supporting changes:**
  - `e2a.config` records the keys it defines (`_CORE_KEYS`), so the export does not depend on what else was imported;
  - `e2a_simulated_llm` names its two keys `CONFIG_KEYS`.
- For the showcase's configuration builder: it reads this document and imports no framework code.

## v1.18.0 • Shared paged index and profile bootstrap

- **`PagedIndex`** (`e2a.PagedIndex`): append-only paged id index on `BaseTransactionalStore`. Same keys (`{name}:head`, `{name}:page:{n}`), 0-based pages, compare-and-set and first-seen iteration dedup as the order-to-cash and settlement-audit copies. `append` still retries without a cap. See [ADR 0013](docs/engineering/adr/0013-share-paged-index-and-profile-bootstrap-by-composition.md).
- **`build_profile_llm`**: explicit profile or `E2A_PROVIDER_PROFILE`, then one fresh simulated service or `bindings_from_profile(name).llm_service`. Core does not import managed providers; a caller may pass `bind_profile`.

## v1.17.0 • Classifier routing and governed reads

- Require a positive confidence floor on bindings in classifier-enabled routers.
- Add governed async dispatch and optional turn budgets for versioned reads.
- Report `reason="delegation_scope"` when delegation excludes every granted binding.
- Use the core identity helper for Firestore conversations and check the fallback against v1.16.1 in CI.
- Document the [classifier migration](docs/capability-declarations.md#migrate-classifier-routes-to-v1170) and [adaptive roadmap](docs/adaptive-orchestration-roadmap.md).

## v1.16.1 • Python core approval freshness

- Allow a trusted verifier to opt into up to five seconds of future observation tolerance. The default is zero.

## v1.16.0 • Python core versioned direct routes

- Let trusted intent routes reference an exact read or compute contract in the existing capability registry.
- Apply configured route confidence thresholds and reuse governed read dispatch, typed validation and per-implementation grants.
- Preserve legacy route bindings and existing workflow dispatch for material operations.

## v1.15.0 • Python core capability resolution and local delegation

- Define trusted versioned business capabilities and strict input and output checks.
- Resolve governed reads through local, REST and MCP bindings with bounded failover.
- Delegate to read-only local specialists using the existing BaseAgent lifecycle,
  request deadline and turn ledger. Add a distinct per-turn delegation limit.
- Keep the existing workflow ownership of material effects. [Migration and rollback](docs/capability-declarations.md).

## v1.14.0 • Python core

- Let read-only agents explicitly submit prepared text for normal evaluation without starting a second inference.

## v1.13.0 • Python core and adapters

- Add optional versioned Firestore conversation history with participant checks, fixed retention and atomic chunk writes.
- Align adapter runtime and package versions. Existing GCP ports keep their prior core compatibility.

## Python core 1.12.0

- Add async access on the shared bridge, scoped reads and a guard against blocking the bridge from itself.
- Add optional route bindings, conversation port and in-memory adapter, operation evidence and per-turn reservations.
- Replace the unused multimodal graph with E2A routing. Its smoke now runs in the base install.
- [Compatibility and migration](docs/adaptive-compatibility.md). Existing lifecycle entry points and Java remain unchanged.

## v1.11.0 — Cloud Run IAM as the identity at ingress and between services (hub design note GCP-01)

Additive. Existing identity sources, presets and workload modes behave as before.

### Added
- **Ingress source `gcp_cloud_run`** (`e2a_adapters.ingress`, and e2a-java's `VerifiedClaims`): the caller's Google ID token, which Cloud Run IAM verified (signature, expiry, audience = the service URL) before the request reached the container. Read from `X-Serverless-Authorization` when the caller sent it, else `Authorization: Bearer`; the payload is read, not verified again. A token without an issuer or a subject, or one that is not a JWT, is a malformed carrier (Python `ValueError`, Java 401). Trustworthy only while the service is not public (no `allUsers` / `allAuthenticatedUsers` invoker); the projects' Terraform refuses those. With it, a Cloud Run service on the free tier (no API Gateway, no Identity Platform) resolves its callers fail-closed instead of taking headers as given.
- **`identity_subject_roles`** (`E2A_IDENTITY_SUBJECT_ROLES`, core, and e2a-java): `{subject: [roles]}`, roles granted by configuration to a verified subject and added to the roles in its claims. A Google ID token names its subject (the service account's or the user's email) and carries no roles, so the deployment grants `tenant:<id>` and action roles to each caller; `identity_tenants_from_roles` and `require_roles()` apply unchanged. Works with any provider.
- **Preset `google_id_token`** (`e2a_adapters.identity`, e2a-java `IdentitySettings.PRESETS`): the subject is `email`. In e2a-java it is the default claim map when the source is `gcp_cloud_run`.
- **Outbound `workload_identity = "gcp_id_token"`** (`e2a_adapters.workload.GoogleIdTokenCredentialProvider`): the service account's Google ID token is itself the credential, with the target's origin as its audience (or the audience `workload_token_scopes` names for a URL prefix). No Entra app and no token exchange: Cloud Run IAM in front of the target verifies it, and the target reads it with `gcp_cloud_run`. Cached per audience like the other modes.
- Tests: `adapters/tests/test_cloud_run_identity.py`, `java/e2a-identity/.../CloudRunIdentityTest.java`.

### Verified in the cloud (25 November 2026)

Run live on Google Cloud Run (five services, the GenAI landscape of hub design note GCP-01): Cloud Run IAM verified the Google ID tokens, `gcp_cloud_run` read them, `identity_subject_roles` granted tenants and roles, and `gcp_id_token` carried the services' calls to each other. What the live run showed, for anyone configuring it:

- **Two issuer spellings.** A person's token (`gcloud auth print-identity-token` as a user) names its issuer `accounts.google.com`; a service account's names `https://accounts.google.com`. With `identity_trusted_issuers` set, list both, or one kind of caller is refused (`issuer '...' is not trusted`).
- **The token must carry an e-mail.** `identity_subject_roles` is keyed by the token's e-mail (preset `google_id_token`). The metadata server's token has it with `format=full`, which `GoogleIdTokenSource` asks for; a token made by `google-github-actions/auth` needs `id_token_include_email: true`, and `gcloud auth print-identity-token --audiences=...` is refused for a federated (keyless) identity. Without an e-mail the caller matches no grant (`the caller is not granted tenant ...`).
- **A fallback ends a workflow.** After a model reply that fails evaluation, `_fallback` runs and the workflow stops (state `evaluation = FALLBACK`). An agent whose later steps must still run should repair its own state inside `_evaluate_output` (a deterministic reading of the request) rather than rely on `_fallback`.

### Changed
- e2a-java is versioned 1.11.0 (equals the tag). `IdentitySettings` gains the component `subjectRoles`; the five-argument constructor remains.

## v1.10.0 — Pub/Sub push delivery for the consumer (hub design note GCP-01)

### Added
- **`e2a_adapters.gcp.PubSubPushDelivery`**: one Pub/Sub **push** request as a `BaseMessageBroker`, so `IdempotentConsumer` settles a message Pub/Sub pushes to an HTTP endpoint (Cloud Run, no always-on worker) exactly as it settles a pulled one, the pattern of `SQSLambdaBatch` for one message. `response_status()` answers the push: 204 when the message is done (processed, a duplicate, or dead-lettered with its reason to `<subscription>-dlq`), 500 otherwise, so Pub/Sub delivers it again by the subscription's retry policy; an unsettled message is never answered 2xx. A body that is not a JSON object is dead-lettered with `e2a_body_error`, not retried forever. Tests with a fake publisher (`adapters/tests/test_pubsub_push.py`).

### Verified in the cloud (25 November 2026)

`PubSubPushDelivery` ran live: settlement-service's events reached audit-ai, and bank lines reached reconciliation, as Pub/Sub push requests to Cloud Run endpoints with dead-letter topics; a redelivered event added no second finding. The endpoint answers after the message is settled, so Pub/Sub's own retry and dead-letter policy apply unchanged.

### Changed
- e2a-java is versioned 1.10.0 (equals the tag); no Java code changed.

## v1.9.1 — One retry rule; AI-DLC failures say whether they can be resent (hub design note EV-01, 2.4)

### Added
- **`e2a.is_retryable(error)`**: can the same request pass if it is run again? An exception that says so itself (a bool `retryable` attribute: `GovernanceRefusal`, or a project's own policy error) is believed; otherwise an invalid value, type or permission is final and anything else is retryable. `BaseAgent.run()` (`state['failure']`), `BaseWorkflow`'s settlement and the AI-DLC orchestrator all use it. A2C's `GovernanceViolationError` declares `retryable = False` (A2C v1.6.0), so an unapproved cloud now settles final (A2C O-2).

### Fixed
- **AI-DLC builds that cannot pass are no longer reported as retryable (family X-9, AI-DLC half).** `AIDLCPipelineOrchestrator.execute_pipeline()` sets `result['retryable']` on every failure, and `result['failure'] = {error, retryable}` when an exception ended the build. Not retryable: a policy error that says so, a non-retryable refusal, an invalid value, type or permission (a Phase C failure is one), an invalid request (`REJECTED_INVALID`). Retryable: transient errors, NFR breaches such as a latency SLO or a quota wait, overload. The dead-letter entry carries the same flag, so a caller or queue does not resend a request that fails the same way every time.
- **The build's claim stays retryable, by design.** The AI-DLC claim key is the project (`project_name:runtime:build_tool:platform`), not the request. A `FAILED_FINAL` claim would answer the developer's corrected request (a new fingerprint) with `CONFLICT` for good, so the project could never be rebuilt. The typed result carries the decision instead. (The workflow settlement of v1.9.0 is unchanged: there the key identifies one request.)

### Changed
- **e2a-java is versioned 1.9.1**, so its version again equals the E2A tag (v1.9.0 left it at 1.8.0). A2C builds generated Java services against `e2a-java` from the tag of the same number. No Java code changed.

### Documents
- Updated after the tag: the E2A framework design document (Section 15.3, the settlement contract), the AI-DLC design document (Sections 6.2 and 10.3; O-4 resolved) and the family system design document (X-9 resolved), Markdown and PDF.

## v1.9.0 — Evaluation across the framework (hub design note EV-01)

Additive, plus two fixes. Existing agents, workflows and gates run unchanged.

### Added
- **`e2a.evals`**, one module for evaluation:
  - **`EvalOutcome`** (`score`, `passed`, `threshold`, `reason`, `grader`, `evidence`). `_evaluate_output` may return one instead of a float. Every evaluation is recorded in `state['eval_outcome']` and as an `evaluation` event in the message log (`eval.score`, `eval.threshold`, `eval.grader`, `eval.fallback`). `state['evaluation']` keeps its meaning (`ACCEPTED` / `FALLBACK`).
  - **Scorers**: `exact`, `contains` (required and forbidden phrases, e.g. citations), `schema`, `refusal`, `no_pii`, `grounded` (through `BaseRAGPipeline.evaluate_answer`), `trajectory` (required, forbidden and ordered tools, argument values, a maximum number of calls, required workflow steps), and `score_case`, which runs the checks a case declares under `expect` (the lowest score wins; an empty `expect` fails).
  - **Online evaluation (backlog B-2)**: the port `BaseOnlineEvaluator`; `BaseWorkflow.execute()` submits a redacted record of each settled run when `config['online_evaluator']` is bound. Sampled (`online_eval_sample_rate`, default 0.1, deterministic by correlation id), budgeted (`online_eval_max_per_minute`), never for a replay, a pause or an interrupted run, and never on the critical path (a failing evaluator is logged as `online_evaluation_failed`, never raised). Implementations: `RecordingOnlineEvaluator` (JSON lines), `OutboxOnlineEvaluator` (an outbox record for a consumer), `ScoringOnlineEvaluator` (scorers in a background thread).
  - **`calibration_report`**: scorer or judge results against human labels: agreement, Cohen's kappa, correlation, and the threshold that best matches the labels.
  - **`promote_candidates`** and `python -m e2a.evals promote`: low-score, fallback, refusal and failed records become redacted **candidate** cases with provenance and an empty `expect`, for a person to review. A candidate fails the gate until reviewed.
- **The run's trajectory**: `ReadAccess` and `ModifyAccess` record every tool call (name, read or modify, scalar arguments, payload hash, outcome, status, latency; denied calls too) and each agent its run, in `state['trajectory']`. Excluded from the request fingerprint.
- **`ProjectReleaseGate`**:
  - a case with `expect` is scored without a scorer: the project implements one hook, `_run_case(case)` (run the service on `case['input']`, return the state). `_score_case` and `_probe` keep failing for a case without `expect` (fail-closed);
  - `eval_trials` (default 1): each case runs that many times; the report has the scores, minimum, standard deviation and pass@k per case; the gate scores the mean;
  - `evidence['run']`: the kind of evidence (`wiring` for a simulated or replayed model, `quality` set by a project replaying a real model's recorded answers, `live` with `E2A_SWAP_LIVE=true`), the profile and the model.
- Configuration keys: `online_evaluator`, `online_eval_sample_rate`, `online_eval_max_per_minute`, `eval_trials`. `docs/config_reference.md` and `reference/env.example` are regenerated from the registry (they had not been since v1.2.1).

### Fixed
- **A non-retryable failure inside an agent is no longer retried** (E2A O-3, family X-9). `BaseAgent.run()` records `state['failure']` (`retryable` from a `GovernanceRefusal`'s own flag; `False` for `ValueError`, `TypeError`, `PermissionError`), and `BaseWorkflow` settles the claim from it: `FAILED_FINAL` instead of `FAILED_RETRYABLE`, so a repeat is answered, not re-run.
- **Replays and conflicts reach the observability engine** (E2A O-10): the short-circuit path of `BaseWorkflow.execute()` hands its log to `observability_engine` like every other path.

### Not changed
- e2a-java: its idempotency store has no retryable flag, so the settlement fix has no Java counterpart yet (follow-up). The evaluation module is Python only.

## Unreleased — documents

### Removed
- **E2A Multi-Cloud Reference (PDF).** It had grown out of date: it showed the v1.1 API and the retired `BedrockLLMService`-style classes, used LangGraph as the reference, named retired models, and treated Meta Llama as if it were a cloud. Its parts now live where they are maintained:
  - concurrency, admission and capacity per cloud: [Cloud Landing Zone](docs/CLOUD_LANDING_ZONE.md) §8.1.5–8.1.6;
  - ports and capability packs: the e2a-managed-providers core design;
  - which model family runs on which cloud, and what each cloud adds: the [models × clouds matrix](https://github.com/subhamviky/e2a-managed-providers/blob/main/docs/design/matrix/MODEL_CLOUD_MATRIX.md), whose section 7 maps each former section to its new home.
- The Strategic Overview, README §16 and the in-memory adapters now point there.

 Service-to-service identity (hub design note SI-01)

Additive, plus one fix. Services in the landscape prove who they are to each other with their own cloud's workload identity, exchanged for one issuer (Entra ID); receivers grant each caller tenants and actions as roles. No secrets.

### Added
- **Service callers** in `BaseIdentityResolver` / `ClaimMapIdentityResolver`. With `identity_tenants_from_roles` (`E2A_IDENTITY_TENANTS_FROM_ROLES`, e.g. `"tenant:"`), the tenant is the one the request names (`X-Tenant-Id`), and only when a role `tenant:<id>` grants it. A missing tenant, or one not granted, is `IdentityRefused`. The tenant claim is not used for such callers. Without the setting, users resolve exactly as before.
- **`require_roles(identity, *roles)`**: `IdentityRefused` unless the identity holds every role, for the action a route performs.
- **e2a-adapters `e2a_adapters.workload`**: outbound workload identity as E2A `BaseCredentialProvider`s, which tools already use.
  - Native token sources:
    - `GoogleIdTokenSource`: the metadata server's ID token.
    - `AwsWebIdentityTokenSource`: STS `GetWebIdentityToken`, IAM outbound identity federation, regional endpoint.
    - `AzureManagedIdentitySource`.
  - `EntraFederatedTokenSource` exchanges a Google or AWS token for an Entra access token (client credentials with the native token as `client_assertion`, audience `api://AzureADTokenExchange`).
  - `WorkloadCredentialProvider` picks the scope by target URL prefix (`workload_token_scopes`) and caches each token until `workload_token_refresh_seconds` (300) before expiry.
  - `workload_credentials(config)` builds it from `workload_identity` (gcp, aws or azure). Unset means no token, as before.
  - Failures raise `WorkloadTokenError`.
- **The preset `entra_service`**: the subject is the calling app (`azp`), with app roles.
- **e2a-java `e2a-identity`** (new module). It implements the same rules in Java:
  - `VerifiedClaims` (Container Apps' principal header);
  - `ClaimMapIdentityResolver` and `requireRoles`;
  - `IdentityAtIngress`, configured by the same `E2A_IDENTITY_*` variables;
  - `IdentityRefused` knows whether it is a `401` or a `403`.
- Configuration keys:
  - core: `identity_tenants_from_roles`;
  - e2a-adapters: `workload_identity`, `workload_entra_tenant`, `workload_entra_client_id`, `workload_azure_client_id`, `workload_aws_region`, `workload_token_scopes`, `workload_token_refresh_seconds`.

### Fixed
- **A `BaseException` inside a workflow step completed the idempotency claim.**
  - `BaseWorkflow` settled the claim in `finally`. A step interrupted by `asyncio.CancelledError`, `SystemExit` or `KeyboardInterrupt` therefore had its claim completed as SUCCEEDED, with partial state as the replayable result. A retry was then REPLAYED with that wrong result.
  - Now the claim is left IN_PROGRESS, as a hard kill would leave it. Once its lease expires, a repeat gets RECOVERY_REQUIRED and a `BaseReconciliationService` takes it over.
  - Found while testing order-to-cash crash recovery (E2A backlog, 17 Nov 2026).

### Tests
- `tests/test_v180.py`: service callers, `require_roles`, a `BaseException` in a step.
- `adapters/tests/test_workload.py`: each token source against fakes, the Entra exchange form, caching and refresh, scope by prefix, a refused exchange, and a service caller at Container Apps ingress.
- `java/e2a-identity`: 8 tests.

## v1.7.5 — Card numbers, not identifiers (egress DLP)

A fix. No API change.

### Fixed
- **Egress DLP's card pattern matched the all-digit tail of a UUID.**
  - The old pattern was `\b(?:\d[ -]?){13,19}\b`. A hyphen is a word boundary, so in `5ede915b-5993-44e2-8a31-4111111111111111` the last group was a candidate. When it passed the Luhn check, it was replaced with `[REDACTED_BY_E2A_DLP]`.
  - The pattern is now `(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])`: 13 to 19 digits, single spaces or hyphens between them, and never joined to a letter, digit, underscore or hyphen on either side. The Luhn check is unchanged.
  - Card numbers written with spaces or hyphens, alone, or after a colon or bracket are still masked.
  - The same weakness in a project's own pattern (order-to-cash `governance.yaml`) caused an intermittent CI failure, fixed there on 16 Nov 2026.
- `tests/test_v175.py`: UUIDs (including 2,000 random ones), digits joined to words, and five card formats in four contexts.

## v1.7.4 — Identity at ingress, per cloud (design note MP-05)

Additive. E2A's `ClaimMapIdentityResolver` (v1.7.0) resolves claims a gateway verified. This release adds what reads those claims where each cloud's platform puts them.

### Added
- **e2a-adapters `e2a_adapters.ingress.verified_claims(source, event=, headers=)`** returns `(claims, verified)`:
  - **`aws_http_api`:** API Gateway HTTP API with a JWT authorizer, from the Lambda event's `requestContext.authorizer.jwt.claims`. A list claim that arrives as one string, `"[a b]"`, becomes a list.
  - **`gcp_api_gateway`:** Google Cloud API Gateway's `X-Apigateway-Api-Userinfo` header (the base64url JWT payload).
  - **`azure_container_apps`:** Container Apps / App Service authentication's `X-MS-CLIENT-PRINCIPAL` header (base64 JSON). The platform's mapped claim names are aliased back to `tid`, `oid`, `sub` and `roles`, so the `entra_id` preset reads them.
  - Without the platform's carrier, `verified` is False and the resolver refuses. A malformed carrier raises `ValueError`.
- **`identity_at_ingress(config, headers=, event=, request_tenant=)`:** the request's E2A `Identity`. It is off (`None`) without an `identity_source`, so local runs take headers as given. With a source configured it fails closed: no carrier, an untrusted issuer, no tenant, or another tenant named by the request raise `IdentityRefused`.
- **The config key `identity_source`** (`E2A_IDENTITY_SOURCE`). The `aws`, `gcp` and `azure` profiles set their cloud's source.
- **The trust note in the module:** a carrier is trustworthy only where the platform guarantees it. On Google Cloud, the backend must accept calls only from the gateway.

## v1.7.3 — A row and its events in one commit (design note MP-05)

Additive. A service that changes a row and announces the change no longer writes the outbox
record in a transaction of its own: the transactional store writes both.

### Added
- **`put_if_version(key, value, version, outbox=[records])`:** the records are committed in the SAME atomic write as the row. They are pending in the store's outbox if and only if the result is `COMMITTED`; a `CONFLICT` or `FENCED` write adds none.
  - A store built without an outbox raises `ValueError` before it writes anything, so the row is never written alone.
  - Stores that can do this declare the capability **`transactional_outbox`**.
- **`e2a.port_contract.check_transactional_outbox`:** 9 scenarios: a committed create and update carry their records; a conflict, a stale version and a fenced write add none; records round-trip and publish as ordinary outbox records; under a race exactly one write commits, with exactly its record.
- **The reference `InMemoryTransactionalStore(outbox=...)`** writes the records under the row's lock.
- **e2a-adapters 1.7.3:**
  - **`DynamoDBTransactionalStore(outbox=DynamoDBOutboxStore)`:** one `TransactWriteItems` with the conditional update and a Put per record (at most 99 records). A transaction conflict is retried; a lost condition is a `CONFLICT`.
  - **`FirestoreTransactionalStore(outbox=FirestoreOutboxStore)`:** one `WriteBatch`; the row write carries its precondition (create, or the update time that was read).
  - **`CosmosTransactionalStore(outbox=CosmosOutboxStore)`:** one transactional batch on the row's partition; the records take the row's partition key. The outbox's pending query already spans partitions.
  - `from_config` on each of these builds the matching outbox store from the same configuration (`outbox_name`), so a profile needs no new keys.
  - The CAS engine (`e2a_adapters.cas`) gains `CasBackend.commit(key, doc, token, outbox, records)`, which a backend overrides when it can write a row and records atomically.
### Fixed
- **`FirestoreOutboxStore.mark_published`** could raise `ValueError` ("Failed to commit transaction in 5 attempts") when several sweepers marked the same record: lock-based Firestore transactions aborted each other.
  - It now deletes the record, and advances the fence, in one atomic write with preconditions: the record must exist; the fence must be unchanged since it was read. Exactly one sweeper wins; the others get `False`.
  - Verified on the emulator: the contract 20 times, a race of 32 sweepers 5 times, and a race of 16 fenced sweepers 5 times.

- Tested: the contract on the CAS engine in memory, DynamoDB on moto, and the race on DynamoDB Local and the Firestore and Cosmos DB emulators.

## v1.7.2 — Consumers for pushed deliveries (design note MP-05)

Additive. What a project needs when its broker pushes messages to it (Lambda with SQS, and
later push subscriptions), and when its handler can resume work it already started.

### Added
- **`IdempotentConsumer.settle(message, source, config)`:** settles ONE received message under its claim and returns what happened: `{message_id, idempotency_key, decision, reason, result, error}`.
  - The decision is one of `processed`, `duplicate` (with the stored result), `deferred`, `retried` or `dead_lettered`.
  - `consume()` calls it for every message, and **`report['messages']`** lists each decision.
  - A synchronous entry point (an HTTP request, a local run) can settle the message it publishes itself, so the queued and the direct paths share one claim.
- **`consumer_resume_expired`** (default false): for a handler that checks what is already done before acting (a resumable one), a redelivery takes over a claim whose owner stopped. Without it, such a message goes to the dead letters for `reconcile()`, which confirms physical truth first.
- **e2a-adapters 1.7.2: `SQSLambdaBatch`** is one Lambda invocation's SQS batch as a broker.
  - ack is the default success; nack reports the record in `batch_item_failures()` (the Lambda response, with `ReportBatchItemFailures`); dead_letter sends it to `<queue>-dlq` with the reason.
  - A body that is not JSON arrives as `{"_raw": ...}`, so it can be dead-lettered with a reason instead of failing the batch.

## v1.7.1 — Durable outbox stores (design note MP-05)

### Added
- **`e2a.port_contract.check_outbox_store`:** 11 scenarios every `BaseOutboxStore` adapter passes:
  - round trip; oldest first; the limit;
  - mark once; an unknown id;
  - fencing (a stale sweeper cannot mark);
  - a race in which exactly one sweeper wins.
- **e2a-adapters 1.7.1, the transactional outbox in each database's own transaction.** A record commits with the business change or not at all:
  - **`DynamoDBOutboxStore`** puts `transact_item(record)` in your `TransactWriteItems`. Pending records are one Query in id order (ids sort by time). `mark_published` deletes the record and advances the fence in one transaction.
  - **`FirestoreOutboxStore`** takes `add(record, transaction=tx)` (or `batch=`). Pending is ordered by `created_at` with no composite index; `mark_published` is one transaction.
  - **`CosmosOutboxStore`** keeps the record in the business document's partition: `batch_operation(record, partition_key)` goes into your transactional batch. Pending is one cross-partition query. The fence and the delete are two conditional writes, because they are in different partitions; a stale double-mark is harmless because consumers deduplicate.
  - All three pass the contract on DynamoDB Local and the Firestore and Cosmos DB emulators.
- **The cloud profiles bind `outbox_store`** (key `outbox_name`, default `default`).

### Changed
- **`PubSubBroker` imports its SDK on first use** (MP-05 follow-up): a profile binds and verifies without google-cloud-pubsub installed.
- **`param_dropped` is logged only for a temperature someone set** (keyword, config, profile or environment), not for the registry default (MP-04 follow-up). A model declaring `sampling: unsupported` no longer warns on every call.

## v1.7.0 — Messaging, identity, secrets and the cloud profiles (design note MP-05)

Cloud infrastructure behind E2A's ports, selected by configuration. The contracts are vendor-neutral and
live in `e2a`; the cloud adapters live in e2a-adapters 1.7.0 (no AI vendor SDK there, by test).
Additive: no signature changes. e2a-adapters, e2a-java and the pins move to `1.7.0`.

### Added (e2a)
- **`e2a.messaging` (N1): exactly-once effects under at-least-once delivery.**
  - `BaseMessageBroker` is the port: publish, receive, ack, nack, dead_letter, receive_dead_letters, ack_dead_letter. `BrokerMessage` is one shape for every broker; tenant and idempotency key travel as attributes.
  - **`IdempotentConsumer`**: `consume()` claims every message in a `BaseIdempotencyStore`.
    - A duplicate or a lost acknowledgement is acked without a second effect.
    - A message another consumer holds is deferred.
    - A deterministic error is dead-lettered (`FAILED_FINAL`).
    - A transient error is retried.
    - An `UNKNOWN` outcome is dead-lettered, never retried blindly.
    - Too many deliveries (`consumer_max_deliveries`) dead-letters the message.
  - **`reconcile()`** (inherited from `BaseReconciliationService`) works the dead letters. It confirms physical truth through `_confirm` before any replay, and settles a dead letter only when its effect is confirmed or replayed.
  - **The outbox:** a `BaseOutboxStore` port with `InMemoryOutboxStore`, and `BrokerOutboxSweeper`. The sweeper publishes only records a consumer can deduplicate, and marks them published under the lease's fencing token.
  - `InMemoryBroker` is the reference broker.
- **`e2a.port_contract.check_message_broker`:** 25 scenarios every broker adapter passes, including:
  - round trip, ack, nack and redelivery count, dead letters;
  - a duplicate delivery, a lost acknowledgement, a poison message;
  - an UNKNOWN outcome reconciled both ways;
  - the outbox.
- **`e2a.identity` (N3):** `BaseIdentityResolver` / `ClaimMapIdentityResolver.resolve(claims, verified, request_tenant)` gives the tenant, subject and roles from claims the gateway verified, through `identity_claim_map`.
  - It raises `IdentityRefused` (a `GovernanceRefusal`) for: unverified claims, an untrusted issuer (`identity_trusted_issuers`), no tenant, or a request naming another tenant.
  - `identity_tenant_map` maps an external directory id to a tenant.
- **The literal-secret rule (N2):** a profile that sets a secret key to a literal value instead of `${VAR}` is recorded (`Profile.literal_secrets`, inherited through `extends`). `Bindings.verify()` warns, and `BasePipeline` fails the release.
- **Seams:** `message_broker`, `outbox_store`, `identity_resolver`, `transactional_store`, `lease`. The ones E2A reads are carried in `Bindings.config()`.
- **Capabilities:** `messaging`, `dead_letter`, `outbox_store`, `identity`, `secret_store`.
- **`BaseReconciliationService._settle_dlq_entry(entry, outcome)`:** a hook with a no-op default, called with each entry's decision.
- **Keys:** `consumer_batch_size`, `consumer_wait_seconds`, `consumer_max_deliveries`, `consumer_retry_delay_seconds`, `identity_claim_map`, `identity_trusted_issuers`, `identity_tenant_map`.

### Added (e2a-adapters 1.7.0)
- **Brokers:** `SQSBroker` (SQS queues, SNS topics, `<queue>-dlq`), `PubSubBroker` (topics and subscriptions, `<subscription>-dlq`) and `ServiceBusBroker` (queues and topic subscriptions, the native dead-letter subqueue).
  - All three pass `check_message_broker`: SQS on moto, Pub/Sub and Service Bus on their emulators.
- **Secret stores (N2):** `SecretsManagerCredentialProvider`, `SecretManagerCredentialProvider` and `KeyVaultCredentialProvider`. Each gives tool calls their auth headers from `secret_headers` (longest target prefix, optional `json_key`), cached for `secret_cache_seconds` so rotation needs no restart.
- **`from_config(config)` on every store and broker,** from registered keys with environment variables. Clients are created on first use, so a profile binds and verifies offline.
- **The cloud profiles** `aws`, `gcp` and `azure` (shipped in the package): stores, broker, secret store and the identity claim map of their cloud. Provider profiles extend them.
- **`e2a_adapters.identity.PRESETS`:** Cognito, Entra ID and Identity Platform.
- **Capabilities** declared on every store.
- **Extras:** `[gcp]` adds Pub/Sub and Secret Manager; `[azure]` adds Service Bus, Key Vault and azure-identity.

### Changed
- **`e2a.bindings` finds profiles shipped in e2a-adapters** (`e2a_adapters/profiles/`). `available_profiles()` now lists `aws`, `gcp` and `azure` when it is installed.
- **CI:** the adapters job also runs the Pub/Sub emulator, and the Service Bus emulator with SQL Edge.

### Not in this release
- **Durable outbox stores** (DynamoDB, Firestore, Cosmos DB) and **the projects on the brokers:**
  - reconciliation's SQS consumer on `IdempotentConsumer`;
  - O2C's outbox on Pub/Sub;
  - audit-ai on Service Bus.

  These are the next step.

## v1.6.1 — Vendor-neutral handling for managed providers (design note MP-04)

What a managed deployment needs from E2A, selected by configuration, capabilities and the
`features` map — never by a provider name. A test now enforces it (`tests/test_neutrality.py`):
`e2a` imports no vendor SDK and compares nothing with a vendor name. Vendor handling stays in
the provider layer (e2a-managed-providers); e2a-adapters gets the matching boundary test (no
model-provider SDK). Additive: no signature changes, and with the new keys at their defaults a
v1.6.0 deployment behaves as before (one exception, the secret scan, is under **Changed**).

### Added
- **Model routes (P8):** `model_routes = [{on: [error kinds | "refusal"], to: model_id, llm_service, max_attempts}]`.
  - A `FAILED` call whose `error_kind` (new on the payload) matches, or a `REFUSED` one, is answered once by the route's model or bound service; the result carries `fallback_from` and leaves no failed key.
  - A route never routes again. A service that declares `refusal_fallback_server` (new capability) falls back on its own side, so E2A takes no refusal route for it.
  - In a profile, `"@<seam>"` names a bound object (`"@delegated_runtime"`); `Bindings.config()` resolves it.
- **Features and structured output (P9):** a bound service declares `features` (or `_features_for(config)`): `structured_output: none` refuses a response schema (`StructuredOutputUnsupported`); `sampling: unsupported` drops temperature; `reasoning: none` drops `reasoning_effort` (each logged `param_dropped`).
  - `reasoning_effort` is one vocabulary: `minimal | low | medium | high | max`.
  - **Every structured result is checked** against the schema it was asked for (`e2a.schema_check`, no new dependency): `structured_output_valid`, `schema_errors`. `structured_output_strict` turns a mismatch into `FAILED` (`StructuredOutputInvalid`).
- **Telemetry and cost (P12):** each result is described once (tenant, correlation, agent, workflow step, status, refusal, fallback, GenAI model and token attributes) through the hook `_record_telemetry`.
  - The default sets them on the active OpenTelemetry span when the API is installed, and passes them to a bound `observability_engine.record_inference` (new on `BaseObservability`: `e2a.llm.inference_total`, `e2a.llm.tokens`, `e2a.llm.cost_usd` through the metric hooks).
  - `model_price_table` adds `cost_usd`. Agents name themselves to the service.
- **Adaptive admission and the quota authority (P7 b, N10):** a provider throttle lowers the pod's admission share (`admission_throttle_decay`, down to `admission_throttle_floor`) and it recovers over `admission_recovery_seconds`, so callers get E2A's typed `AdmissionTimeout` instead of more 429s.
  - `quota_authority: gateway` skips E2A's token bucket when a gateway enforces quota (concurrency permits stay).
- **Scopes (P3):** `scopes = {"tenant:<id>": {...}, "agent:<name>": {...}}` overlays config per call: tenant first, then agent. `scoped_config()` is applied by `BaseAgent.run` and `BaseWorkflow.execute`.
  - An agent scope may bind its own `llm_service`, which replaces the prototype's `DelegatedAgent`.
  - Unregistered keys and keys that identify the request (`tenant_id`, `idempotency_*`, ...) are refused.
- **`DelegatedRuntime` (P15, `e2a.delegated`):** the base for managed agent runtimes, bound as one agent's model step.
  - Read tools only (`MaterialToolRefused`); host-side tool calls go through the tool's own `execute()` for the request's tenant.
  - Sessions are bounded by `delegated_max_turns` (`DelegatedTurnLimit`).
- **`BaseReranker` port (P17):** `BaseRAGPipeline.reranker`. `_rerank` is no longer abstract: its default uses the reranker, else keeps index order, cut to `rerank_top_n`.
  - Embedding models and vector indexes may declare `dimensions`; `check_dimensions` refuses a mismatch (in `RAGPipeline` and `Bindings.verify()`).
  - Profiles take `recommends`: a missing recommended capability is a warning (`Bindings.warnings`), not a failure.
- **Classifier guardrails (P21):** `ManagedGuardrailStage` (ingress) and `ManagedGuardrailEgressStage`, with `GuardrailVerdict`. A subclass implements `_screen`.
  - E2A owns the rules: the fields screened are `guardrail_fields`; a block is `FirewallRefusal`; an unavailable classifier fails closed unless `guardrail_fail_open`.
- **Pipeline checks (P24):** `BasePipeline` verifies the deployment's bindings first (`bindings=`), and builds `artifact_matrix` when it is set.
- **MCP (P19):** `MCPToolService(server_url, credential_provider)` gives one instance per server, each with its own identity. `BaseToolService._auth_headers` is the hook. `BaseMCPServer.export_tool_manifest(fmt='mcp' | 'declarations')` is the same list as `tools/list`.
- **Keys:** `model_routes`, `structured_output_strict`, `reasoning_effort`, `model_price_table`, `quota_authority`, `admission_throttle_decay`, `admission_throttle_floor`, `admission_recovery_seconds`, `guardrail_fields`, `guardrail_fail_open`, `delegated_max_turns`, `artifact_matrix`, `secret_scan_paths`, `scopes`.

### Changed
- **`BasePipeline` runs a built-in secret scan** before the project's own scans, over `secret_scan_paths` (default `src`).
  - It matches only high-confidence credential shapes: cloud access keys, model-provider and GitHub tokens, private keys.
  - A line can opt out with `e2a: allow-secret`, and `secret_scan_paths: []` turns the scan off.
- **`register_config_key`:** two casts are the same meaning when they read the default's environment spelling alike. A provider package's earlier registration of a key E2A now owns (`guardrail_fields`) keeps importing.

## v1.6.0 — Contracts for managed providers (design note MP-02)

The vendor-neutral contracts lifted from the managed-providers prototype (assessment MP-00).
Additive: nothing is removed, and no existing signature changes. Vendor knowledge (wire
codecs, provider SDK adapters) stays out of E2A.

### Added
- **`e2a.llm_types` (P5):** canonical `Message`, `ToolCall`, `ToolDeclaration`, `Usage`, `StopReason` and `ModelResult`.
  - They read and write the dicts E2A already passes around.
  - Tool arguments are always a parsed dict.
  - `_dispatch_upstream_call` may return a `ModelResult` or the dict, as before.
- **Typed refusals (P6):** `ModelRefusal`.
  - A transport raises it, or returns `stop_reason: refusal`.
  - `process_inference` then returns status **`REFUSED`**: not `FAILED`, never retried, never counted toward the circuit, not a failed key.
  - **`BaseAgent` routes a refusal to `_fallback`** (`state['model_refusal']` records it), so no subclass has to know the new status.
  - `stop_reason: max_tokens` marks the payload `truncated`.
- **`e2a.capabilities` (P4):** capabilities a bound object declares (`capabilities`, or the hook `_capabilities_for(config)`).
  - Names come from a registry; a provider package adds its own with `register_capability`, and an unknown name is an error.
- **`e2a.bindings` (P1):** `bindings_from_profile()`, `Bindings`, `Profile`.
  - Seams are bound from a profile file and built lazily; `verify()` checks capabilities at startup.
  - **Only registered provider packages may be bound** (entry-point group `e2a.providers`, or `register_provider_package`): a profile cannot import arbitrary code.
  - JSON profiles need nothing; YAML needs the new extra `e2a-framework[profiles]`.
  - `extends`, `${VAR:-default}` placeholders, and unknown fields and seams are errors.
  - E2A ships the profile **`simulated`** (`SimulatedLLMService`).
- **The profile configuration layer (P2):** `resolve_config` reads `kwargs > config > env > profile > default`.
  - The profile's values travel as `config['profile_settings']`, so an environment variable overrides a profile value, and `RequestContext`'s per-request snapshot is unchanged.
  - `provider_options` (`{provider: {...}}`) is the one untyped channel; only transports read it.
- **`BaseCredentialProvider` (P20):** with `TokenCredentialProvider` as the default (it reads `auth_token`).
  - A bound `credential_provider` gives `BaseToolService` the headers it passes to `_send_request` as `auth_headers`.
- **DLP and injection patterns from configuration (P13):** `dlp_patterns`, `injection_patterns`, `dlp_patterns_replace`.
  - Validators are named (`luhn`, `iban_mod97`); there is no code in configuration.
  - Patterns are compiled when the service is constructed, so a bad one fails at startup.
- **`e2a.port_contract.check_llm_service` (P25):** ten scenarios a model adapter must meet, driven through its own wire by a responder:
  - the canonical conversation;
  - text, tool call, structured output, stream;
  - refusal, DLP, a throttle then a retry;
  - stop reason, truncation.
- **Keys:** `provider_profile`, `profile_settings`, `required_capabilities`, `provider_options`, `credential_provider`, `dlp_patterns`, `injection_patterns`, `dlp_patterns_replace`.

### Changed
- **`register_config_key`** accepts a key registered again with the same meaning (environment variable, default, type, secrecy) even if its description differs: the first registration is kept. Before, a package that had registered a key E2A later adopts (the prototype's `provider_profile`) failed at import.
- e2a-adapters and e2a-java follow the version: `1.6.0` (no code change).

## v1.5.1 — Model-call retries and three smaller fixes (design note MP-01)

Found while assessing the managed-providers proposal (hub MP-00). Nothing is removed, and no
existing signature changes.

### Fixed
- **Model calls are retried (P7).** `process_inference` called the upstream with `max_retries=0`, so a model call was never retried, and every 429 counted toward the circuit breaker like an outage.
  - Now a failure is classified (`ErrorClass`, through a new protected hook `_classify_error` with a default, `e2a.classify_error`). Only transient, throttled and overloaded failures are retried, up to `llm_max_retries` (default 2).
  - `Retry-After` is honoured, and never past the request deadline; a `Retry-After` beyond `llm_retry_after_cap` (default 30 s) is not waited for.
  - **Throttling no longer counts toward the circuit breaker** (`circuit_counts`).
  - Deterministic (4xx), auth and unknown failures are not retried. An unknown failure still counts toward the circuit, as before.
  - Streaming is unchanged: a stream is not retried.
- **Provider metadata is kept (P6).** `payload['metadata']` was overwritten with `{model_id, tokens_used}`. Now the transport's `metadata` is kept (the base fields win), and `stop_reason`, `usage` and `provider_request_id` are copied to the payload when the transport returns them.
- **The reranker receives the query (P17).** `retrieve()` now calls `_rerank(results, config, query=..., **kwargs)`, so a cross-encoder can score query-passage pairs. A `_rerank` override that does not accept `**kwargs` would need it: every override in the E2A family does.
- **`framework_version` in log records (P12)** is the installed version (it said `e2a-v1.0` in every release).

### Added
- `ErrorClass`, `classify_error` in `e2a` (and `e2a.core`).
- `ResiliencePolicy.call(..., counts_for_circuit=, delay_for=)`. Both are optional; every existing caller behaves as before.
- Keys: `llm_max_retries` (2), `llm_retry_on` (`["transient", "throttled", "overloaded"]`), `circuit_counts` (`["transient", "overloaded", "unknown"]`), `llm_retry_after_cap` (30).
- `tests/test_v151.py`: 28 tests.

### Changed
- e2a-adapters and e2a-java follow the version: `1.5.1` (no code change).

## v1.5.0 — Firestore and Cosmos DB adapters (design note D-03)

Additive: nothing changes for code on v1.4.0.

### Added
- **`e2a_adapters.cas`:** the four ports written once, over any document store that can create-if-absent and replace-if-unchanged.
  - `CasIdempotencyStore`, `CasTransactionalStore`, `CasLease` and `CasCheckpointStore`, over a small `CasBackend`.
  - After a lost race the port reads again and re-decides; it never overwrites.
  - `InMemoryCasBackend` proves the engine on the port contract kit without any database.
- **`e2a_adapters.gcp`** (`e2a-adapters[gcp]`): Firestore.
  - `create()`, and `update()` with a `last_update_time` precondition.
  - ABORTED (lock contention) counts as a lost race: nothing was written.
  - The `ttl` timestamp field is for a TTL policy.
- **`e2a_adapters.azure`** (`e2a-adapters[azure]`): Cosmos DB, NoSQL API.
  - `create_item()`, and `replace_item()` with the ETag and `IfNotModified`.
  - The item id is the partition key; escaped ids keep the original key in `e2a_key`.
  - The `ttl` field is in seconds.
- **Tests:** every backend passes the whole contract kit, races included, on its emulator:
  - Firestore emulator and Cosmos DB emulator (vNext);
  - DynamoDB Local for DynamoDB;
  - the CAS engine in memory.
- **CI:** the adapters job starts the three emulators and installs every extra; a skipped backend is listed (`-rs`).

### Changed
- e2a-java follows the version: `1.5.0` (no code change).

## v1.4.0 — Production adapters, AWS first (design note D-02)

Additive: nothing changes for code on v1.3.0.

### Added
- **`e2a.port_contract`, the port contract kit.** One behavioural suite per foundation port, for any adapter whatever its backend:
  - `check_idempotency_store`: 24 scenarios (claim, replay, fingerprint conflict, retryable and final failure, lease expiry and recovery, stale owner, UNKNOWN outcome, explicit expiry, a concurrent race);
  - `check_transactional_store`: 13 (create-if-absent, compare-and-set, conflict with the current version, fencing, put, delete, exact round-trip, a race);
  - `check_lease`: 11 (exclusive, owner-checked renew and release, expiry, strictly increasing fencing tokens, a race);
  - `check_checkpoint_store`: 8 (save and load, tenant isolation, decide exactly once, a race).

  Each takes a factory `make(clock)` and a `FakeClock`, and fails naming the scenario. The in-memory reference adapters pass all of them (`tests/test_port_contract.py`).
- **`e2a-adapters` 1.4.0** in [`adapters/`](adapters/README.md), a separate distribution so boto3 stays out of the core package:
  - `e2a_adapters.aws`: `DynamoDBIdempotencyStore`, `DynamoDBTransactionalStore`, `DynamoDBLease`, `DynamoDBCheckpointStore`;
  - one condition expression per state change; only `ConditionalCheckFailedException` counts as a lost race, and every other error is raised;
  - they share the application's table under `E2A#…` partitions (one per key);
  - wall-clock leases with an injectable clock; the `ttl` attribute for garbage collection only;
  - values stored as JSON, refused over 350 KB;
  - the lease keeps its fencing counter across release, so tokens never go back.

  Tested on moto: the four contract suites, plus the table layout, a non-condition error and the size limit.
- **CI:** an `adapters` job installs the core and the adapters and runs their tests and strict conformance.
- **The concurrent races run on DynamoDB Local** (Amazon's emulator, which evaluates condition expressions atomically), in CI and wherever `DYNAMODB_LOCAL_ENDPOINT` is set.
  - On moto the kit runs without them (`race=1`): moto's in-process backend is not atomic under threads, so those scenarios failed about one run in eight without proving anything about the adapter.
  - The kit's `race` argument documents this: a value below 2 leaves the race scenario out, and is only for backends that are not atomic under threads.

### Changed
- e2a-java follows the version: `1.4.0` (no code change).

## v1.3.0 — The v1.1 agent hooks and get_endpoint are removed

Announced in v1.2.0 and prepared in v1.2.3 (design note V13-01): every codebase in the family already runs without them.

### Removed
- **The v1.1 agent hook adapters.**
  - A `BaseAgent` subclass hook with the v1.1 keyword signature (`config=None, **kwargs`, no `ctx`) is now refused when the class is defined: a `TypeError` naming the hook. It was deprecated with a warning in v1.2.
  - `BaseAgent.run` has one order, the v1.2 one.
  - In a workflow of declared steps (`_build_workflow(self, ctx)`), a v1.1 workflow hook is a `TypeError`.
- **`BaseToolService.get_endpoint()`,** the public alias deprecated in v1.2. A subclass that defines `get_endpoint` is refused when the class is defined; implement `_get_endpoint`.
- `_contract.warn_legacy`, which is no longer needed.

### Changed
- **`e2a.conformance` is strict by default.**
  - R2 (a protected hook called from outside its class) and D1 (a removed public method) are errors.
  - `--lenient` reports them without failing, while migrating; `--strict` is accepted and does nothing.
  - `failed(findings, strict=True)` is the default.
  - D1 now reports `get_endpoint` on any subclass of a class with `_get_endpoint`.
- **`BasePipeline._verify_scaffold_contracts`** is strict by default (`conformance_strict=True`).
- **Tests:** the tests that exercised the adapters now check that v1.3 refuses them. 79 tests pass.
- **e2a-java:** version `1.3.0`, unchanged.

### Kept, on purpose
- **`e2a_base`:** the re-export of the `e2a` package.
- **The v1.1 workflow form:** a graph plus `_get_agent`, with no `ctx`. It was never deprecated, and A2C's SDLC workflow and the reference orchestrator use it.
- **The v1.1 governance hooks** of an engine without stages.
- **The mirrored `state['tenant_id']` and `state['correlation_id']`.**

## v1.2.3 — Preparing for v1.3 (design note V13-01)

Nothing is removed and no contract changed; this release makes E2A's own code ready for v1.3.

### Changed
- **The reference orchestrator** (`multimodal_orchestrator.py`) uses the v1.2 hooks:
  - `RAGAgent` retrieves in `_prepare` and scores with the pipeline's public `evaluate_answer`;
  - `APIToolAgent` and `MCPToolAgent` are deterministic agents whose tool call is the material `_act`, with the typed result deciding `state['outcome']`;
  - `FallbackAgent` is on the v1.2 hooks.
  - Its workflow keeps the v1.1 workflow form (a graph and `_get_agent`), which v1.2 never deprecated.
- **The reference smoke scripts:** their test agents and tools use the v1.2 hooks and `_get_endpoint`. The propagation script now checks that the propagated fields arrive in `ctx`.
- **e2a-java:** version `1.2.3`, unchanged.

### Added
- **A guard** in `tests/conftest.py`: a test that uses the v1.1 adapters fails, unless it is marked `@pytest.mark.v11_adapters`. The six tests marked this way exercise the adapters on purpose and become the tests that v1.3 refuses them.
- **`tests/test_smoke_scripts.py`:** runs the scripts with warnings shown and fails on any v1.1 adapter use.
- **Result:** 79 tests pass.

## v1.2.2 — A release gate every project can reuse, and e2a-java

### Added — `e2a.release` (design note C-04, D-1)
- **`ProjectReleaseGate`**, a `BasePipeline` whose generic stages work as they are: a secret scan (`scan_paths`, `SECRET_PATTERNS`), `pytest`, the capacity equation plus `e2a.conformance` (strict by default), and `compileall`. The domain stages are one hook per case: `_score_case(case)` over `evals/golden.json` (the average is held to `faithfulness_threshold`) and `_probe(case)` over `evals/redteam.json`. A missing set is reported as `NOT_CONFIGURED`, not as a pass.
- `python -m e2a.release [--root] [--skip-tests] [--report] [--config]`; a project gate calls `run_release_gate(gate_class=...)`. `gate_report()` adds the evidence (secret hits, the test summary, conformance findings, one row per case, red-team failures).
- `load_cases()` reads an evaluation or red-team set (a list, or an object of lists with `kind`) and names what is wrong with it. `scan_secrets()` is the one list of secret patterns A2C's Phase C also uses.
- `tests/test_release_gate.py`: 12 tests (79 in all).

### Added — e2a-java (design note D-01, plan item G-4)
- **`java/`**: the E2A runtime for Java 21, released with this tag at version `1.2.2`:
  - `e2a-core`: `RequestContext`, `IdempotencyStore`, `ReadAccess` / `ModifyAccess`, governance stages, `LlmService`, `BaseAgent` with the v1.2 lifecycle, `BaseWorkflow` with declared steps and one claim;
  - `e2a-cqrs`: the Deterministic CQRS profile, extracted from financial-settlement-platform;
  - `e2a-spring-jpa`: `JpaIdempotencyStore`, auto-configured for Spring Boot 3.5;
  - `e2a-test`: the `AgentContract` JUnit kit.
- **Tests:** 27 tests, plus a `java` CI job.
- **How services consume it:** there is no package registry. They build it from this tag in their CI (`java/README.md`).

### Changed
- Version `1.2.2`. No Python contract changed.

## v1.2.1 — Documents for v1.2 (docs only)

No code changes; the package version moves to 1.2.1 so the documents have a tag. Everything below describes v1.2.0.

### Design documents
- **Agentic core** (`docs/design/core/`): v1.2 folded in — the `e2a` package (7.1), request context and accessors (new 6.6), the v1.2 agent lifecycle and hooks (8.2), governance stages (8.7), declared steps and `resume()` (8.1, 9.3), RAG ports and the façade (8.5), `_get_endpoint` and `serve_async` (8.6), the conformance kit (new 8.18), a v1.2 extension skeleton (12.2), verification (67 tests), use cases UC-14 to UC-16, invariants INV-14 to INV-17, observations O-14 to O-17 with the status of the ones fixed since, a new Section 15 "What v1.2 changes", and traceability anchors pointing at the package modules. Two new diagrams: `31_v12_agent_run`, `32_v12_workflow_steps`.
- **CQRS profile** (new Section 16), **AI-DLC profile** (new Section 15) and **family system design** (new Section 15): what v1.2 (and A2C v1.2.0) means for each; shared-contract homes and anchors updated.
- The four Word documents are regenerated from the Markdown in the same house style; `docs/design/common/style.puml` (the shared PlantUML style) is restored.

### Playbooks, landing zones and references
- **Implementation Playbook:** new Section 2.20, "E2A v1.2 — Contracts and Migration Guide" (package layout; migrating agents, governance and workflows, with examples run against v1.2; conformance); the Governed Entry Point principle replaces the "Single Rule"; the `e2a_base.py` listing is marked as the v1.1 reference.
- **CQRS and AI-DLC playbooks:** v1.2 notes.
- **Cloud landing zone:** Principle 1 is now "Governed Entry Points = Governed Ingress"; new 9.2 maps the v1.2 contracts (stages, accessors, context, steps and checkpoints, conformance) to landing-zone components. **AI-DLC landing zone:** Phase A output for v1.2 services.
- **Strategic overview, whitepaper, multimodal note:** v1.2 wording (governed entry points, request context, stages, conformance).
- **Configuration reference:** source moved to `e2a/config.py`; how v1.2 resolves settings once per request (`ctx.setting`). The registry itself did not change.
- **Master Abstraction Reference (.docx):** section 2.2 is the Governed Entry Point rule, with the v1.2 capabilities and conformance rules. **MultiCloud Reference (.docx):** examples import from `e2a` and raise `GovernanceRefusal` (they imported `GovernanceViolationError`, which is A2C's, not E2A's).

## v1.2.0 — Governed entry points, request context, stages, declared steps

Design: the v1.2 design notes in the o2c-platform-hub repository (roadmap/design/).

### Step 1 — Package structure and test suite (no behaviour change)
- **`e2a` package (E-12):** the framework is split from the 3,300-line `e2a_base.py` into one module per contract area: `e2a.core`, `config`, `resilience`, `observability`, `governance`, `validation`, `llm`, `agents`, `workflows`, `rag`, `tools`, `ports`, `pipeline`, `infra`. The code moved without changes; imports between modules are explicit.
- **`e2a_base` is a compatibility module:** it re-exports every name it defined in v1.1.x (the same objects), and the standard-library names that `from e2a_base import *` used to provide.
- **pytest suite (E-14):** `pytest tests` runs every reference smoke script against the installed package, plus package-layout tests (all v1.1 names importable, one home per public name, every module importable on its own). CI runs it.
- `smoke_test_llm_service.py`: the "no `os.getenv` outside the registry" check now covers every module of the package.

### Step 7 — Proof: O2C migrated (findings fixed in the framework)
Migrating the O2C assistant (branch `feature/e2a-v1.2` of order-to-cash-agentic-ai) found four gaps, fixed here:
- **Screening before reading.** A v1.2 agent ran `_prepare` (reads, retrieval) before the firewall, so an unscreened request (PII, an injection) could reach a retriever. Ingress stages now have a `phase`: `'screen'` stages (capacity, token budget, sandbox, firewall, custom ones by default) run **before** `_prepare`; `'decide'` stages (`ApprovalStage`) run after it, because they need the facts it read. `enforce_governance_gate(…, phase=…)`; no phase runs all, as before.
- **The checkpoint holds the state at the pause** (after the step's `_prepare`), so the approver sees what the decision is about (the priced order); the step runs again from its start on resume.
- **A deterministic agent's response** is what its steps put in `state['response']` (it was always `None` without a model step, so a replay returned no result).
- **Conformance:** framework data attributes a subclass sets (`stages`, `tool_policy`, …) are no R3 finding; `checkpoint_store` is not a setting of the request context.
Result: O2C's 39 tests and the three-service landscape demo pass on the migrated code; the unmigrated v1.1.2 O2C code also passes its 39 tests on v1.2.

### Step 6 — Conformance kit (design note 05 §3; rules from note 01)
- **`e2a.conformance`** checks the Governed Entry Point principle (a public method per genuine capability, delegating to protected hooks and framework-owned private methods): **R1** a framework-owned public or private method overridden (error); **R2** a protected hook called from outside its class (warning; an error with `--strict`, the v1.3 default); **D1** a deprecated public hook overridden (`get_endpoint`); **R3** an extra public method, a review note. The rule sets are read from the e2a classes, and subclasses are followed across files. `python -m e2a.conformance src/ [--strict] [--quiet]` exits 1 on an error; CI runs it strictly over the framework and reference code.
- **`AgentContract`** pytest kit: run() never raises on a hook error; a model step below `min_confidence` falls back and commits nothing; nothing material after the deadline; the request tenant reaches the result.
- **`BasePipeline._verify_scaffold_contracts`** is no longer abstract: by default it runs the rules over `conformance_paths` (findings in `self.conformance_findings`). It no longer requires exactly one public method per class.
- The reference multi-agent orchestrator calls `evaluate_answer()` instead of the protected `_evaluate_answer()` (an R2 finding in E2A's own code). Docs: the principle is restated in the overview, design and playbooks.

### Step 5 — Workflow steps and resume (design note 05 §1, note 01 E-17)
- **`Steps`, `Step`, `Route`:** a v1.2 workflow (`_build_workflow(self, ctx)`) declares its agents in order, with `when` (skipped and recorded), `stop_if` and `material`. All steps run under one context, one deadline, one log and **one idempotency claim**, taken before the first material step (before the first step when none is marked), so a read-only request takes no claim and a repeat of a material one is REPLAYED as a whole. Each step is recorded in `state['steps']` (status DONE / SKIPPED / FALLBACK / REFUSED / PAUSED, latency); a fallback or a refusal ends the workflow. No loops, parallel branches or graphs.
- **`BaseWorkflow.resume(checkpoint_id, decision, config, tenant_id=…)`:** a paused step stores a checkpoint (`config['checkpoint_store']`, new port `BaseCheckpointStore`, `InMemoryCheckpointStore`). `resume()` refuses an unknown checkpoint or another tenant's, a second or concurrent decision, and a decider `_authorize_decision` rejects (default: four eyes), each as `ResumeRefused` with its `code`. An approval continues **at the paused step** under the original idempotency key; a rejection executes nothing. New protected hooks: `_authorize_decision`, `_rehydrate_state`. A v1.1 workflow that pauses gets a checkpoint too and is resumed by running it again, approved.
- **Defaults instead of abstract hooks:** `BaseWorkflow._validate_workflow` / `_get_agent` (not needed with Steps); `BaseAgent._apply_policy` (no-op), `_handle_error` (records `state['errors']`), `_evaluate_output` / `_fallback` (required only when the agent has a model step). A v2 agent records `state['evaluation']` (ACCEPTED / FALLBACK).
- The default request fingerprint ignores workflow bookkeeping and the approval decision, so an approved resume is the same request, not a CONFLICT.

### Step 4 — Entry points (design note 01, principle E-15: one governed pathway, several public capabilities where they are real)
- **RAG ports:** `BaseEmbeddingModel` (`model_id`, `embed_documents`, `embed_query`) and `BaseVectorIndex` (`upsert`, `delete`, `search`). With `embedding_model` / `vector_index` set, `BaseRAGPipeline` and `BaseIndexingPipeline` have working defaults for `_embed_query`, `_search_index`, `_embed_documents`, `_write_index` and `_delete_from_index` (namespace `f'{namespace_prefix}_{tenant}'`); those hooks are no longer abstract.
- **`BaseRAGPipeline.evaluate_answer(answer, retrieved)`:** public, delegates to `_evaluate_answer`; agents and release gates no longer call the protected hook.
- **`RAGPipeline` façade:** `ingest` / `retrieve` / `evaluate_answer` over the two pipelines, which stay separate classes; a different embedding model on either side is refused at construction.
- **`retrieve(…, ctx=…)` and `ingest(…, ctx=…)`:** the tenant (and correlation) come from the request context; a different `tenant_id` keyword is refused.
- **`BaseMCPServer.serve_async`:** the same JSON-RPC surface for async hosts; awaits the tool on the running loop.
- **`BaseToolService._get_endpoint`:** the endpoint is a protected hook; `get_endpoint` stays as a deprecated alias. A v1.1 subclass that overrides `get_endpoint` keeps precedence (also over `RestToolService`'s own `_get_endpoint`), with one `DeprecationWarning`.

### Step 3 — Governance as stages (design note 04)
- **`e2a.stages`:** `IngressStage` / `EgressStage` and the built-in stages `CapacityStage` (with `InflightLimiter` and dependency breakers), `TokenBudgetStage` (reads `ctx.setting('max_token_budget')`), `ApprovalStage` (raises `ApprovalRequired`, a `DehydrationInterrupt`), `SandboxStage`, `FirewallStage` (injection patterns, maximum length, redaction of state fields) and `RedactionStage` (egress); `compile_redactions` / `redact_text` for policy files.
- **Typed refusals:** `GovernanceRefusal` (`code`, `stage`, `reason`, `retryable`) with `CapacityRefusal`, `TokenBudgetRefusal`, `FirewallRefusal`, `SandboxRefusal`, `ToolRefusal`, each also the exception type v1.1 raised (`NFRViolationError`, `ValueError`, `PermissionError`). A refused v1.2 agent run records `state['refusal']`.
- **`BaseGovernanceFramework.stages` and `tool_policy`:** a subclass that declares stages runs them in order (ingress at the gate, egress at redaction); `tool_policy` ({agent: [tools]}) limits each agent's `io_read`/`io_modify`. The v1.1 hooks are no longer abstract (safe defaults); a v1.1 subclass runs exactly as before, now with typed refusals.
- **v1.2 agents run the gate *and* their own `_apply_policy`.**

### Fixed
- **`BaseAgent.run` with a `governance_engine` failed since v1.1** (`got multiple values for argument 'io_config'`): `io_config` was passed both as the gate's argument and inside the shared keywords. Regression test added.

### Step 2 — The declared-parameter propagation contract (design note 02) and the act/confirm steps (note 03)
- **`e2a.context`:** `RequestContext` (frozen: tenant, correlation, idempotency key, deadline, `settings` resolved once for every registry key plus application keys, trace), `MessageLog` and `FailedKeys` (outputs), `ReadAccess` (`io_read`: replay-safe tools, named resources) and `ModifyAccess` (`io_modify`: material tools, always with an idempotency key, typed outcomes; a transport failure is UNKNOWN). Tools declare `material = True`; each accessor refuses the other kind, and an agent's `allowed_tools` limits both.
- **Declared hook parameters:** a hook that declares `ctx` receives exactly the parameters it declares, from those its step offers; declaring one the step does not offer (for example `io_modify` in `_prepare`) is an error. No `**kwargs`.
- **`BaseAgent.run(…, ctx=…)`** for v1.2 agents: `_prepare` → governance gate **and** `_apply_policy` → `_build_messages` (`None` = no model step) → infer → evaluate/fallback → `_act` (only after an accepted evaluation, never after the deadline) → `_confirm` (sets `state['outcome']`; default: UNKNOWN > NOT_COMMITTED > COMMITTED) → redaction. A v1.1 agent runs exactly as before, with one `DeprecationWarning` per class.
- **`BaseWorkflow.execute`** creates the context once (or takes `ctx=`) and hands it to a `BaseAgent` as one object; agent-like objects without the v1.2 signature (A2C's agent chain) still receive the v1.1 keywords.
- **`BaseToolService.execute(…, ctx=…)`:** the tenant and the deadline come from the context.
- `tests/test_contract.py`: 14 tests.

## v1.1.2 — Fixes from the Order-to-Cash projects

### Fixed
- **Token budget (E-1):** `max_token_budget` given in `config` is now enforced by the governance gate. `io_config` only carries `io_`-prefixed keys, so in v1.1.1 the budget never reached the gate.
- **MCP `tools/call` (E-2):** `BaseMCPServer.serve()` completes the async tool call and returns a finished JSON-RPC result instead of an un-awaited coroutine.
- **Latency SLO (E-3):** a breach detected at the end of `BaseAgent.run()` is recorded in `state['slo_breached']` and logged, no longer raised. Raising after the run reported committed effects as failures; enforcement before effects is the request deadline's job.

### Added
- `BaseRAGPipeline._embed_query()` (E-4): a protected hook for query embedding (previously a private method returning a placeholder).
- `run_sync(coro, timeout)` (E-5): the public bridge from synchronous code to async tools, on the framework's shared loop.
- `BaseValidationService._result(valid, errors, agent_name, correlation_id, **extra)` (E-6): build results, with extra fields, from a subclass.
- `reference/smoke_test_v112.py` (11 checks; fails on v1.1.1).

### Compatibility
- No public signature changes. Callers that worked around these issues (an own `io_config` with the budget, awaiting MCP results, embedding inside `_search_index`, `_run_on_bridge_loop`, building `ValidationResult` by hand) keep working.

## v1.1.1 — Propagation fixes

### Fixed
- `BaseWorkflow.execute()`: propagation fields passed as keywords (`idempotency_key`, `correlation_id`, `io_config`, `tenant_id`, `message_log`, `failed_keys`) are resolved once and no longer forwarded a second time to `agent.run()` and the hooks. In v1.1.0 a client `idempotency_key=` or `correlation_id=` keyword raised `TypeError: got multiple values for keyword argument`.
- `BaseToolService.execute()`: `tenant_id` now reaches `_build_payload()` and `_send_request()` (it already reached `get_endpoint()`), so a transport can scope the call to the tenant.

### Added
- `reference/smoke_test_propagation.py` (7 checks), run by CI on Python 3.11 and 3.12.

### Changed
- CI uses `actions/checkout@v6` and `actions/setup-python@v6` (Node 24).

### Compatibility
- No public signature changes. Code that worked around v1.1.0 (client key in `state['idempotency_key']`, tenant in the tool payload) keeps working unchanged.

## v1.1.0 — Consumable framework

### Added
- `pyproject.toml`: E2A installs as the `e2a-framework` package from a git tag; the reference modules keep their flat import names.
- `reference/e2a_simulated_llm.py`: `SimulatedLLMService`, a deterministic rule-based `BaseLLMAgentService` for offline development, CI and reproducible builds, with token and cost accounting.
- `reference/smoke_test_simulated_llm.py` (10 checks) and a GitHub Actions workflow running the smoke tests on Python 3.11 and 3.12.

## Concurrency and idempotency

### Added
- **Concurrency model across the framework docs:** ownership by invariant, effectively-once effects under at-least-once delivery, atomic claims, leases and fencing, deadlines, compare-and-set (CAS) artifact ownership, and gateway-only model calls.
- **Claim statuses** `CLAIMED`, `REPLAY`, `IN_PROGRESS`, `CONFLICT`, `RECOVERY_REQUIRED`, `FAILED_FINAL`, and settlement as retryable, final or `UNKNOWN`.
- **Claim namespaces:** `g2c:<generator_key>`, `p0:<scaffold_key>`, `a2c:<project_name>:<project_type>:<target_cloud>`, `aidlc:<build_key>`.
- **Implementation Playbook, Section 2.19:** concurrency for the Agentic profile.
- **Cloud Landing Zone** and **MultiCloud Reference:** concurrency, admission and capacity sections, with a new capacity and admission figure.
- **AI-DLC pipeline** (`reference/ai_dlc_pipeline.py`):
  - `build_key` is the pipeline identity (`project_name:runtime:build_tool:platform`); `generator_key` remains as a deprecated alias and is not G2C's `generator_key`.
  - New `phase_reached` values: `REJECTED_INVALID`, `SKIPPED_IN_PROGRESS`, `REJECTED_CONFLICT`, `REJECTED_OVERLOAD`, `RECOVERY_REQUIRED`, `FAILED_FINAL`.
  - The build lease is max(`idempotency_lease_seconds`, remaining deadline + 60 s).
  - `deadline` and tenant propagate to G2C.
  - A validation tier (`a2c_validation_service`, default `DevPlatformValidationService`) runs before `SDLCWorkflow`, which receives a deep copy of the `dev_request`.
  - `a2c_sdlc.enabled` without an inherited generator is `REJECTED_INVALID`; without a `dev_request` it is `FAILED_A2C`.
  - `_ArtifactRegistryAdapter` presents `artifact_store` as G2C's registry (`artifact:<path>` → `{refs, created_by, deleted}`).
- `reference/smoke_test_aidlc_concurrency.py`: 26 checks using in-memory doubles. `smoke_test_aidlc_integration.py` (a2c-framework, 15 checks) runs AI-DLC over the real G2C, P0 and A2C.
- **Design documents** under `docs/design/` in both repositories (E2A core, CQRS, AI-DLC and family system in e2a-framework; A2C, G2C and P0 in a2c-framework), each with diagrams and a Word copy.

### Changed
- **Saga compensation:** never deletes outputs vouched for by a settled claim. Deleting an orphaned abstract class is opt-in (`config['compensation_delete_orphan_abstract']`) and only the creator may do it, after the last reference is released. A `G2C_P0_DONE` (Phase C) failure keeps the outputs and releases the reference.
- **Validation** moved from a per-agent `_validate_state` to `BaseValidationService.validate()` with per-agent `_validate_<agent_name>` validators and an ABAC entitlement gate.
- **A2C, G2C and P0 Framework References:** aligned with the reference implementation (`a2c_base.py`, `base_generator_agent.py`, `inherited_generator.py`), including the code-aligned `CodeCriticAgent` (score = min of model score and deterministic NFR-pattern score), G2C template mode and claim namespaces.
- **AI-DLC Implementation Playbook and Landing Zone:** `SDLCWorkflow` is now described as implemented (`execute` inherited from `BaseWorkflow`); embedded code regenerated from the repository file; saga compensation figure redrawn for the rules above.

### Notes
- With `compensation_delete_orphan_abstract` set, deleting a shared base makes later replays return `recovery_required` until the claim record is reconciled; it is off by default.
- All tests use in-memory doubles and scripted model responses. Nothing here has been validated against live services, and template-mode tests prove the sequence, not model quality.
- `docs/images/aidlc_capacity_admission.png` is referenced by `docs/AIDLC_LANDING_ZONE.md` but missing from the repository.
