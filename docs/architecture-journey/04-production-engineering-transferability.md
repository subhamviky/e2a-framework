# 4. Production engineering transferability

> **From enterprise production engineering to cloud-native and agentic AI: the responsibilities that carry over, the mechanisms that change, and the evidence for each.**

Documents [1](01-invariants-across-runtimes.md) and [2](02-deterministic-to-probabilistic.md) compare application architecture. This document adds what an engineer who has run enterprise systems in production looks at first: background execution, asynchronous integration, workload sizing, concurrency, scheduling, recovery. It explains the reasoning. The tables are in [`reference/mapping-tables.md`](../../reference/mapping-tables.md#operational-engineering-mapping), each row with a "where the correspondence stops" cell and an evidence tag.

## 1. The foundation

My engineering background is in enterprise production systems, including over a decade (since 2015) of ownership of a shared charge-calculation platform. In that work the problems were business-process problems before they were technology problems: a charge must be calculated once and correctly, an adjustment must be controlled, settlement must agree with what was charged, and a difference must be found and explained. Much of the work ran in the background and was decoupled from its callers with asynchronous remote calls, and it was operated, monitored and recovered in production.

None of that is specific to one vendor. The cloud-native versions of these concerns (queues, jobs, schedulers, replicas, locks, traces, pipelines) have counterparts I could recognize and test, rather than learn from nothing. What I had to learn was the *new* part: what each mechanism guarantees and what it does not. The operational table also covers mechanisms I know from public documentation rather than from operating them; it says "enterprise-runtime mechanism", not "my experience", for those.

## 2. Business invariants that carry across

The reference applications ([financial-settlement-platform](https://github.com/subhamviky/financial-settlement-platform), [payment-reconciliation-engine](https://github.com/subhamviky/payment-reconciliation-engine), [order-to-cash-agentic-ai](https://github.com/subhamviky/order-to-cash-agentic-ai), [enterprise-finance-genai-assistant](https://github.com/subhamviky/enterprise-finance-genai-assistant)) are independent, synthetic implementations of financial scenarios: settlement, reconciliation, orders and approvals. They are not reproductions of any product. What they exercise are invariants that held in the enterprise systems I worked on and that I wanted to test in new runtimes:

- an effect is applied once, however often the request is repeated;
- related records stay consistent with each other;
- an adjustment is bounded and approved;
- the books can be reconciled, and a difference is explained, not hidden;
- every change can be audited, and a failure can be recovered.

## 3. Cloud-native operational responsibilities

Reading the [operational mapping](../../reference/mapping-tables.md#operational-engineering-mapping) as a table hides the main lesson, which is that *each cloud mechanism controls a different part of the same problem*. Two examples show it.

**Workload sizing is not one setting.** In an enterprise runtime the batch size, the number of parallel workers and the server's worker capacity are separate dials with separate failure modes. In the cloud, batch size, per-instance concurrency, the number of replicas and the broker's delivery settings are again separate dials, and they interact: a larger batch lowers per-message overhead but raises the cost of a redelivery; more instances raise throughput until a shared dependency saturates. The portfolio implements the batching and per-message settlement, and it bounds instances. It has no load test, so it makes no throughput claim.

**A message broker is not a queue with the same guarantees.** An enterprise runtime serialized related asynchronous calls through a named queue and tracked them for you. A broker orders only within an ordering key, only if enabled on the subscription, and redelivers. The Google Cloud documentation says as much for [Pub/Sub ordering](https://docs.cloud.google.com/pubsub/docs/ordering). The reconciliation engine therefore does not rely on delivery order at all: it matches the oldest open item first as an application rule, and it takes a durable claim per statement line so a redelivered or half-finished line is finished or skipped, not repeated.

## 4. Agentic AI extends the same responsibilities

| Established responsibility | Agentic extension | What is genuinely new |
|---|---|---|
| Remote service invocation | Model invocation | Probabilistic output, tokens, provider load and routing |
| Information retrieval | Retrieval-augmented generation | Semantic relevance, grounding and ranking |
| Read and write operations | Tools (REST, MCP) | The model chooses the tool; authorization and selection are separate problems |
| Service capabilities | Agent capability boundaries | Bounded autonomy |
| Orchestration | Agent workflows | Execution paths that are not fixed in advance |
| Request context | Agent state and memory | Context-window limits |
| Interface contracts | Tool and agent schemas | Contracts a model must be able to read |
| Unit and regression tests | Evaluations | Statistical variability, semantic correctness |
| Business validation | Deterministic policy gates | Adversarial input, prompt injection |
| Exception handling | Fallback and recovery | Invalid or invented output, model failure |
| Monitoring | Agent and model telemetry | Tokens, tool traces, grounding scores |

Evaluations extend conventional quality assurance and do not replace it: the deterministic unit, integration and contract tests still run first, and the model's behaviour is measured on top of them (document 2).

## 5. Where the correspondence stops

- A managed runtime shares one session, authorization and transaction context between caller and callee; independent services do not, so each must be given and must verify its own.
- The runtime tracked asynchronous calls and retries for you; a broker, a scheduler and a job service each retry in their own way, and idempotency becomes your responsibility.
- Capacity is elastic, billed and subject to cold starts. A fixed pool of workers is not.
- Rollback of code does not roll back data.
- A model adds a source of variation and a new class of attack that has no counterpart in a deterministic runtime.

## 6. Evidence, and what kind it is

| Evidence | Meaning here |
|---|---|
| Professional production experience | Responsibilities handled in commercial enterprise environments, stated at profile level and not documented in these repositories |
| Transferable architectural reasoning | The correspondences and their limits in this series |
| Independent implementation validation | Code, automated tests, synthetic workloads, a real Google Cloud deployment and live-model evaluations in these repositories |
| Unvalidated production characteristics | Commercial cloud scale, real customer adoption, sustained AI production operation: **not claimed** |

Every row in the operational table says whether its right-hand side is implemented here, only designed, or only a concept.

## 7. Scope, confidentiality and evidence

The architectural mappings in this documentation are informed by professional enterprise engineering experience and use publicly documented concepts, standard business concepts and generally established software engineering principles. They describe corresponding responsibilities, not identical implementations, architectural boundaries or operational guarantees.

No employer's proprietary source code, confidential product architecture, customer data, internal configuration or non-public implementation detail is reproduced. The cloud-native and agentic implementations are independently developed reference systems on synthetic data. Professional enterprise experience, independent implementation evidence and direct commercial experience with newer stacks are kept distinct.

## 8. Public references

Verified when this document was written:

- Google Cloud, [Pub/Sub message ordering](https://docs.cloud.google.com/pubsub/docs/ordering): ordering is per ordering key, and the subscription must enable it.
- Google Cloud, [Cloud Run concurrency](https://docs.cloud.google.com/run/docs/about-concurrency): the maximum concurrent requests per instance is configurable.
- Google Cloud, [Cloud Scheduler overview](https://docs.cloud.google.com/scheduler/docs/overview): targets are HTTP endpoints or Pub/Sub topics, and delivery is at least once.

For the enterprise-runtime concepts (background processing, asynchronous remote calls, the unit-of-work and lock concepts, and the RESTful application programming model) the vendor's public help portal documents each; I have not linked individual pages here until each link is checked.
