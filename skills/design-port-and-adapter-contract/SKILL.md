---
name: design-port-and-adapter-contract
description: Design or review a portable contract between application code and a replaceable provider, such as a store, broker, model service or secret manager, without assuming the providers are equivalent. Use when adding a provider, writing an adapter, or deciding what an interface should promise. Produces the port's guarantees, the adapter obligations, the contract tests and the declared gaps. Advisory only.
---

# Design a port and adapter contract

## When to use
- Introducing a port (an interface the application depends on) or a new adapter for a provider.
- Someone claims "it works the same on every cloud".
- Reviewing what an adapter must prove before it can be used.

## When not to use
- Choosing a provider for cost or features: compare capabilities with the provider documentation instead.
- Designing replay safety itself: use `design-replay-safe-execution`.
- Deciding whether to abstract at all: use `decide-abstraction-boundary`.

## Procedure
1. **Write the guarantee the application needs,** in terms of behaviour, not a product: for a claim store, "one conditional write moves absent to in-progress; a stale owner cannot complete". Keep the port small and free of provider vocabulary.
2. **Separate three things:** the port (what the application may rely on), the adapter (how one provider meets it) and the configuration (which adapter, which settings).
3. **List the guarantees providers differ on** (ordering, consistency, transactions, size limits, retry and expiry behaviour) and decide for each: the port requires it, the adapter must emulate it, or the application must not rely on it.
4. **Write the contract tests once, against the port,** and run every adapter through them, including races. An adapter that passes only on a happy path has not met the contract. Use local emulators in CI where they exist, and say which adapters have been run only against a simulator.
5. **Declare the gaps in a capability table:** per provider, which features are real, which are simulated, which are unsupported. Fail clearly on an unsupported feature; do not degrade silently.
6. **Keep identity, tenancy and secrets out of the port's callers' hands** where possible: bind them at the edge so an adapter cannot be handed another tenant's credentials.
7. **State the portability claim carefully:** application code that depends only on the port should change little between adapters. Deployment, infrastructure, provider capabilities and the adapter itself still differ.

## Boundaries
- A port is a promise only when a contract test checks it. Do not describe an untested adapter as portable.
- Do not claim semantic equivalence between provider services, or live behaviour from simulated transports.
- This skill designs and reviews. It writes no adapter and holds no credentials.

## References
- [Vendor-neutral ports, provider adapters](../../README.md#45-vendor-neutral-ports-provider-adapters)
- [Multi-cloud architecture and the portability claim](../../README.md#16-multi-cloud-architecture)
- The port definitions and the contract suite: [`reference/e2a/ports.py`](../../reference/e2a/ports.py) and [`reference/e2a/port_contract.py`](../../reference/e2a/port_contract.py)
- [Cloud platform portability mapping](../../reference/mapping-tables.md#cloud-platform-portability)
- [Provider capability matrix](https://github.com/subhamviky/e2a-managed-providers/blob/main/docs/CAPABILITY_MATRIX.md) and [what remains unverified](https://github.com/subhamviky/e2a-managed-providers/blob/main/docs/CHALLENGES.md)

## Evidence
Proposed skill behavior (unvalidated). The ports, the contract suite and the adapters tested on emulators are in this and the provider repositories, and the provider documents say which profiles have run live; an initial activation check on one host and model has been run (see [the evaluation](../EVALUATION.md)), but the quality of the advice has not been validated.

Example prompts that should activate it: "What must a new message-broker adapter prove before we use it?"; "Is our interface too tied to one cloud's API?" Prompts that should not: "Which model is best?"; "Fix this adapter's typo."
