---
name: design-release-gate-and-evidence
description: Design or review a release gate and the evidence it relies on, including how to classify evidence honestly (simulated wiring, emulator, live synthetic, production). Use when defining what must pass before release, reviewing an evaluation report, or when a claim about quality or readiness needs the right evidence behind it. Produces gate stages, pass criteria, the evidence kind per stage and the claims the evidence does not support. Advisory only.
---

# Design a release gate and its evidence

## When to use
- Defining what must be true before a service or an AI-assisted change ships.
- Reviewing an evaluation report, a gate result or a readiness claim.
- Comparing two models or runs and deciding what the numbers do and do not prove.

## When not to use
- Designing the controls themselves: use `design-governed-agent` and `design-replay-safe-execution`.
- Planning the build order: use `apply-nfr-first-sequence`.
- Approving a release. This skill designs and reviews a gate; it does not pass or fail one.

## Procedure
1. **List the stages and what each protects against.** A representative gate covers: static security (secrets, dependency and code scans), scaffold or convention compliance, conformance to the framework's rules, evaluation (a golden set), compilation of the deployable artifact, dynamic security (a red-team set), and the deployment rollout with rollback.
2. **Give every stage a pass criterion that a machine can decide,** and a rule for what a failure blocks. A gate that a person can wave through without a recorded reason is not a gate.
3. **Make the cases the gate uses reviewable files,** generated or written, kept with the project: a golden set for expected behaviour and a red-team set for refusals and attacks, each with a fact-based scorer where possible, not only a model-based one.
4. **Label the evidence kind of each result:** wiring (a simulated model or stand-ins, which tests the checks around the model), emulator or CI, live synthetic (a real model or a deployed service on synthetic data), or production. Record the model, trial count, latency and cost where available.
5. **State what each kind does not prove.** Simulated wiring does not show how well a real model answers. A single live run does not show a rate. One cloud deployment on synthetic data does not show production behaviour.
6. **Never carry a score across runs.** A result belongs to its model, version, data and date. Do not quote a score from another model or run, and say when a run could not be completed (a model that was unavailable is a finding, not a pass).
7. **Close the loop:** findings that change the code go back as tests, and the report says which findings did.
8. **Write the claims the evidence supports,** and the ones it does not, in that report.

## Boundaries
- A gate shows that checks passed. It does not show that the system is correct or ready for production; do not infer that from a green run.
- Do not bypass or soften a failed stage. Do not claim a quality score the run did not produce.
- Advice only. This skill runs no gate and changes no configuration.

## References
- [Evaluation, observability and cost](../../README.md#15-evaluation-observability-and-cost)
- [Claim classification and evidence categories](../../README.md#18-claim-classification)
- The reusable gate: `ProjectReleaseGate` in [`reference/e2a/release.py`](../../reference/e2a/release.py)
- [Controlled delivery in the operational mapping](../../reference/mapping-tables.md#operational-engineering-mapping)
- [What the NFR check proves and does not (A2C)](https://github.com/subhamviky/a2c-framework/blob/main/README.md#what-the-nfr-check-proves-and-what-it-does-not)
- [An evaluation report that keeps evidence kinds apart (reference assistant)](https://github.com/subhamviky/enterprise-finance-genai-assistant/blob/main/docs/EVALUATION_REPORT.md)

## Evidence
Proposed skill behavior (unvalidated). The gate is implemented and used in the reference applications, and the evaluation report applies the evidence labels described here; an initial activation check on one host and model has been run (see [the evaluation](../EVALUATION.md)), but the quality of the advice has not been validated.

Example prompts that should activate it: "What should block this release?"; "Can we say model A is better than model B from these runs?" Prompts that should not: "Deploy this."; "Summarize the changelog."
