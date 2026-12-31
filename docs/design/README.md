# Design documents

<!-- e2a-docs-link -->
**Documentation:** [Enterprise-to-Agentic (E2A) Framework Documentation](https://subhamviky.github.io/e2a-docs/) · [Where E2A fits](https://subhamviky.github.io/e2a-docs/why/) · [Family guide (PDF)](https://github.com/subhamviky/e2a-docs/blob/main/pdf/E2A_Family_Guide.pdf)
<!-- /e2a-docs-link -->

Detailed HLD and LLD documents for the E2A profiles and the family as a whole. Each folder holds the document as Markdown, its diagrams (PNG images plus PlantUML and Graphviz sources) and a PDF copy.

| Folder | Document | Read it for |
|---|---|---|
| [`core/`](core/E2A_FRAMEWORK_DESIGN.md) | E2A Framework — Agentic Core | Base classes, store ports, governance, observability, the inference gateway, the concurrency model |
| [`cqrs/`](cqrs/E2A_CQRS_DESIGN.md) | E2A Deterministic CQRS Profile | The command/query profile |
| [`aidlc/`](aidlc/E2A_AIDLC_DESIGN.md) | E2A AI-DLC Profile | `AIDLCPipelineOrchestrator`, admission, phases A–C, saga compensation |
| [`system/`](system/E2A_FAMILY_SYSTEM_DESIGN.md) | E2A Family System | How E2A, P0, G2C, A2C and AI-DLC fit together; claim namespaces; shared artifacts; open system-level gaps |

The P0, G2C and A2C documents are in the `a2c-framework` repository under `docs/design/`.

### Family and consumer design documents in other repositories

| Repository | Document (Markdown · PDF) | Read it for |
|---|---|---|
| e2a-orchestration | [Orchestration design](https://github.com/subhamviky/e2a-orchestration/blob/main/docs/design/E2A_ORCHESTRATION_DESIGN.md) · [PDF](https://github.com/subhamviky/e2a-orchestration/blob/main/docs/design/E2A_Orchestration_Design.pdf) | The optional adaptive LangChain evidence loop on E2A inference, logical capability reads, conversation turns and proposal dispatch |
| a2c-framework | [P0](https://github.com/subhamviky/a2c-framework/blob/main/docs/design/p0/P0_FRAMEWORK_DESIGN.md) · [G2C](https://github.com/subhamviky/a2c-framework/blob/main/docs/design/g2c/G2C_FRAMEWORK_DESIGN.md) · [A2C](https://github.com/subhamviky/a2c-framework/blob/main/docs/design/a2c/A2C_FRAMEWORK_DESIGN.md), each with a PDF in its folder | Architecture to code: bootstrap, generation and governed engineering artifacts |
| e2a-managed-providers | [Core design](https://github.com/subhamviky/e2a-managed-providers/blob/main/docs/design/core/E2A_MANAGED_PROVIDERS_CORE_DESIGN.md) · [PDF](https://github.com/subhamviky/e2a-managed-providers/blob/main/docs/design/core/E2A_Managed_Providers_Core_Design.pdf); [all provider designs](https://github.com/subhamviky/e2a-managed-providers/blob/main/docs/design/README.md) | Managed AI services behind E2A contracts, chosen by profile |
| e2a-managed-providers | [Concrete agents design](https://github.com/subhamviky/e2a-managed-providers/blob/main/docs/design/CONCRETE_AGENTS_DESIGN.md) · [PDF](https://github.com/subhamviky/e2a-managed-providers/blob/main/docs/design/CONCRETE_AGENTS_DESIGN.pdf) | Application specialists consuming E2A: business case to evals |
| enterprise-finance-genai-assistant | [Assistant design](https://github.com/subhamviky/enterprise-finance-genai-assistant/blob/main/docs/design/GENAI_ASSISTANT_DESIGN.md) · [PDF](https://github.com/subhamviky/enterprise-finance-genai-assistant/blob/main/docs/design/GenAI_Assistant_Design_Document.pdf) | The consuming GenAI application |
| order-to-cash-agentic-ai | [O2C design](https://github.com/subhamviky/order-to-cash-agentic-ai/blob/main/docs/design/O2C_DESIGN.md) · [PDF](https://github.com/subhamviky/order-to-cash-agentic-ai/blob/main/docs/design/O2C_Design_Document.pdf) | Governed order workflows |
| financial-settlement-platform | [Settlement design](https://github.com/subhamviky/financial-settlement-platform/blob/main/docs/design/SETTLEMENT_PLATFORM_DESIGN.md) · [PDF](https://github.com/subhamviky/financial-settlement-platform/blob/main/docs/design/Settlement_Platform_Design_Document.pdf) | Double-entry ledger, outbox, saga compensation |
| payment-reconciliation-engine | [Reconciliation design](https://github.com/subhamviky/payment-reconciliation-engine/blob/main/docs/design/RECONCILIATION_DESIGN.md) · [PDF](https://github.com/subhamviky/payment-reconciliation-engine/blob/main/docs/design/Reconciliation_Design_Document.pdf) | Deterministic matching and replay-safe resolution |

The Markdown, the diagrams and the PDFs show v1.29.0.

All four were read against the code of v1.28.0. Their numbered sections keep the structure of v1.2.0, and a change stands where it applies, with its release; the core document's Section 15 summarises v1.2 and what came after. The PlantUML diagrams share `common/style.puml`; the Graphviz diagrams carry their style inline.

## Build the diagrams and PDFs

[`tools/build_docs.py`](../../tools/build_docs.py) builds every image from its `.dot` or `.puml` file, and every PDF from the present Markdown. [`docs/pdfs.json`](../pdfs.json) lists the PDFs and their sources. From the repository root:

```bash
export PLANTUML_JAR=/path/to/plantuml.jar
python tools/build_docs.py .            # images, then PDFs; --diagrams or --pdfs for one of them
python tools/build_docs.py . --check    # fails when a PDF lacks text of its Markdown
```

It needs pandoc, Graphviz, Java with PlantUML, poppler (`pdfinfo`, `pdftotext`), and `pip install playwright beautifulsoup4` with `playwright install chromium`. A document with Mermaid diagrams also needs `MERMAID_JS=/path/to/mermaid.min.js`. The first argument can be the folder of another repository that has a `docs/pdfs.json`.

Do not edit an image or a PDF by hand: change its source and build again.

The Python files in `reference/` (the `e2a` package) remain the reference for line-level detail.

**Concrete-agent implementation:** The [managed-providers Concrete Agents design](https://github.com/subhamviky/e2a-managed-providers/blob/main/docs/design/CONCRETE_AGENTS_DESIGN.md) is the authoritative application-level HLD/LLD, with business use cases, specialist/MCP/A2A workflows, testing and evidence gates. The [core E2A design](core/E2A_FRAMEWORK_DESIGN.md) now explains how these application responsibilities realize reusable E2A contracts. The framework and the application design have separate ownership; no live managed deployment is implied.

## Current Python extensions and design snapshots

Use the [adaptive compatibility and rollout guide](../adaptive-compatibility.md),
[capability contracts](../capability-declarations.md), [adaptive roadmap](../adaptive-orchestration-roadmap.md)
and [implementation playbook](../IMPLEMENTATION_PLAYBOOK.md) alongside the HLD
and LLD below. These maintained guides cover additions after the original design
exports. Consult current release guidance before selecting an API or pin.

### The Master Abstraction Reference

[E2A_Master_Abstraction_Reference.pdf](../E2A_Master_Abstraction_Reference.pdf) describes **v1.2**, and most of its class listings are in the older v1.1 style. It was converted from a Word file that is not in this repository, so it is not rebuilt. Its principles, the concurrency ports (Section 6.5) and the choice of a concurrency control (Section 6.6) still help. These statements are wrong for v1.28.0:

| The PDF says | v1.28.0 | Read instead |
|---|---|---|
| `BaseWorkflow` builds a LangGraph graph; `_route_intent` chooses one agent | `_build_workflow` returns `Steps` with `Step` and `Route`. The core does not use LangGraph | [Core design, Section 15](core/E2A_FRAMEWORK_DESIGN.md#15-what-v12-changes) |
| Agents are built with `(config, state)`; hooks are `_build_messages(state)` and so on | No such constructor. Hooks declare `state`, `ctx`, `io_read`, `io_modify`; `_prepare`, `_act` and `_confirm` are missing in the PDF. The v1.1 hooks were removed in v1.3 | [Playbook, Section 2.20](../IMPLEMENTATION_PLAYBOOK.md) |
| `approved_agents`, `approved_models`, `approved_tools` and `approved_workflows` block what they do not list | The core does not read them, so they protect nothing. Use `tool_policy` and `allowed_tools` | [Configuration reference](../config_reference.md) |
| `max_tokens` stops a run | The core does not read it. Use `max_token_budget` with `TokenBudgetStage`, and `max_output_tokens` | [Configuration reference](../config_reference.md) |
| A slow agent, tool or `retrieve()` raises `NFRViolationError` | A slow agent run is recorded in `state['slo_breached']`. Tools and `retrieve()` have no such check; `timeout` and the deadline bound a tool call | [Configuration reference](../config_reference.md) |
| `retrieve(text=, doc_id=, metadata=)` also indexes, and generates an answer | `BaseIndexingPipeline.ingest()` indexes. `retrieve()` only searches and refuses unknown arguments | [Core design, Section 8](core/E2A_FRAMEWORK_DESIGN.md#8-low-level-design--class-contracts) |
| The class switches `idempotency` and `async_mode` | They do not exist. `_requires_idempotency_claim` and a `material` step decide about the claim | [Core design, Section 15](core/E2A_FRAMEWORK_DESIGN.md#15-what-v12-changes) |
| The four foundation classes share no code and have hooks such as `_define_network` | `run_pipeline`, `provision_landing_zone`, `record_telemetry` and `enforce_governance_gate` are implemented, with other hooks | [Core design, Section 8](core/E2A_FRAMEWORK_DESIGN.md#8-low-level-design--class-contracts) |
| Conformance rule R2 is a warning | R2 is an error since v1.3; R4 and D1 were added | [`conformance.py`](../../reference/e2a/conformance.py) |
| `min_faithfulness`, `embed_model` and `reranker_model` are settings | `faithfulness_threshold` and `embedding_model`; a reranker is bound as an object | [Configuration reference](../config_reference.md) |

It does not contain what came later: governance stages, checkpoints, provider profiles, evaluation, conversations and capabilities.

### Current abstraction responsibilities

| Abstraction | Framework-owned lifecycle | Application-owned decision |
|---|---|---|
| [`BaseAgent` and `LLMOnlyAgent`](../../reference/e2a/agents.py) | Governed agent lifecycle, inference entry point and application hook ordering. | Choose a deterministic operation, governed inference or investigation. Supply prompts, scoped dependencies and acceptance criteria when needed. |
| [`BaseWorkflow`, `Steps`, `Route`](../../reference/e2a/workflows.py) | Explicit step sequencing, routing and workflow recovery boundaries. | Classify material effects, install governance stages, supply stable keys and define authoritative outcome confirmation. |
| [`CapabilityRegistry` and `CapabilityReadTool`](../../reference/e2a/capability_resolution.py) | Validate versioned typed declarations, eligibility and governed reads. | Register trusted bindings and derive live grants. The model can suggest a capability and arguments. |
| [`LocalAgentDelegate`](../../reference/e2a/agent_invocation.py) | Bound in-process read-only delegation and share trusted scope. | Select vetted specialists, limit data access and decide how unavailable or partial evidence is handled. |
| [`RequestContext`, `ReadAccess`, `ModifyAccess`](../../reference/e2a/context.py) | Carry context and provide distinct read and material access boundaries. | Resolve identity, register services, enforce operation entitlements and handle an unknown effect. |
| [`TurnBudget`](../../reference/e2a/adaptive.py) and [`ConversationStore`](../../reference/e2a/conversation.py) | Reserve bounded resources and expose versioned conversation persistence. | Choose budget and retention policy. Keep specification, approval, ledger and workflow state in their authoritative services. |

Reusable contracts serve existing use cases. Applications can call a plain
function or existing cloud SDK where it meets the business and operational
requirements. [Abstraction trade-offs](../architecture-journey/06-abstraction-restraint-and-design-tradeoffs.md)
