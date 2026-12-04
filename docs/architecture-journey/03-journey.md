# 3. The journey: spikes, frameworks, completed projects

> A record of how the framework emerged, checked against the repositories' history. Where this document gives a date, it comes from a commit or tag; where it gives none, the order is what is known.

## 1. The sequence

0. **Production engineering foundation.** The business scenarios (charges, settlement, reconciliation, approvals) and the engineering concerns (background execution, asynchronous decoupling, controlled adjustments, recovery) come from enterprise production work; see [document 4](04-production-engineering-transferability.md). E2A and A2C did not exist in that work, and nothing here reproduces an employer's systems.
1. **Spikes.** Three architecture experiments, each built to see whether an enterprise responsibility survives a change of runtime: a settlement platform (Java services, Kafka, Redis, Spring AI), a serverless payment-reconciliation intake on AWS, and a five-agent order-to-cash design on LangGraph and Bedrock. Each is preserved: `spike/v1-original` branches and `spike-v1` tags in [financial-settlement-platform](https://github.com/subhamviky/financial-settlement-platform/tree/spike/v1-original), [payment-reconciliation-engine](https://github.com/subhamviky/payment-reconciliation-engine/tree/spike/v1-original) and [order-to-cash-agentic-ai](https://github.com/subhamviky/order-to-cash-agentic-ai/tree/spike/v1-original).
2. **Repetition became abstraction.** The same responsibilities kept reappearing in different clothing: a claim before acting, a typed outcome after, a policy gate, a trace id, an outbox. E2A's first commit is 19 April 2026; its first public form was a mapping table and a thesis ([document 1](01-invariants-across-runtimes.md) is its grown-up version). The first tagged release is v1.1.0.
3. **From mapping to contracts.** The mapping became runtime code: the `e2a` package split (v1.2), governance stages and typed refusals, workflow steps with resume, and a conformance kit that fails a build when a subclass bypasses the lifecycle. A propagation contract in the style of the enterprise object frameworks (act, then confirm, with context carried explicitly) landed on 12 November 2026.
4. **Generation.** P0 (scaffold), G2C (the agent classes) and A2C (the NFR modules, infrastructure and delivery workflow) generate a service on E2A. A manifest records the hash of every generated file, so what a person changed can be seen; since A2C v1.7.0 it can also record whether a change *completed* a skeleton or *corrected* the generator.
5. **Providers and algorithms.** e2a-managed-providers binds a model through a profile (Bedrock, Vertex, Foundry, Gemini API, standalone), and capability-oriented-dsa keeps matching and similar decisions deterministic.
6. **Closing the loop.** The spikes were rebuilt on the frameworks: [financial-settlement-platform](https://github.com/subhamviky/financial-settlement-platform) (CQRS ledger with saga and outbox, plus a Python audit agent), [payment-reconciliation-engine](https://github.com/subhamviky/payment-reconciliation-engine) (DSA-governed matching; the agent proposes and rules decide; AWS and then Google Cloud bindings), [order-to-cash-agentic-ai](https://github.com/subhamviky/order-to-cash-agentic-ai) (five E2A agents, governed tools, human approval, release gate), and a fourth service built wholly through the pipeline, [enterprise-finance-genai-assistant](https://github.com/subhamviky/enterprise-finance-genai-assistant). The landscape was verified on a real Google Cloud project on 25 November 2026.

## 2. What changed my mind along the way

Each is written down in the repositories (ADRs and post-incident reviews), because the corrections are the useful part.

- **Presence is not proof.** The generated NFR check proved a pattern existed, not that it behaved. A review pointed out the generated retry helper retried every action, including non-idempotent ones. It was real. A2C v1.7.0 made the helper safe by default and generates contract tests that fail against the old module (A2C ADR 0009).
- **A metric can measure the wrong thing.** A latency SLO measured a scheduler's own calls until a user-facing metric replaced it (assistant post-incident review 0013); log-based metrics showed no data until the answer line was logged as plain JSON on stdout (review 0012).
- **Cleanups need ownership.** Stale reconciliation items piled up until a cleanup path and a match-oldest-first rule existed (assistant post-incident review 0003).
- **Rollback can leave debris.** A failed break drill left a bad URL in the service template; the fix set it on every deploy and restores it automatically (assistant post-incident review 0011).
- **Honest numbers.** "56% of generated files unchanged" is not "56% passed without correction", and the leverage document says so.

## 3. What is and is not validated

| Claim | Status |
|---|---|
| The responsibilities in document 1 are carried by tested code | Validated on synthetic data, with tests in each repository and drills on one real cloud project |
| The services recover from the injected failures | Each drill is a single run; the failure matrix in CI repeats the logic |
| The model proposes while rules decide | Tested, with a red-team set and a release gate; the sets are small |
| The framework saves effort | **Not established.** There is no counterfactual and effort was not tracked |
| Production readiness | **Not claimed.** No production traffic, real customers or real money |

## 4. Reading order for a reviewer

1. This document, then [document 1](01-invariants-across-runtimes.md) for the reasoning.
2. The [E2A README](../../README.md) for the framework, and the [platform-leverage document](https://github.com/subhamviky/enterprise-finance-genai-assistant/blob/main/docs/engineering/product/platform-leverage.md) for what the reuse measurably bought and what it does not show.
3. One project end to end, for example the assistant's engineering records (ADRs, post-incident reviews, SLO policy).
