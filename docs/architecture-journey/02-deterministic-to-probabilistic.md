# 2. From deterministic to probabilistic

> **Claim.** When the consumer of a system becomes an LLM-driven agent, the system gains a probabilistic component at its edge. The responsibilities in [document 1](01-invariants-across-runtimes.md) do not become softer. The design rule is to let the model *propose* and keep everything that *decides, mutates or proves* deterministic.

## 1. What changes when the caller is a model

| In a deterministic system | With an LLM-driven agent |
|---|---|
| The caller chooses an operation by name | The model chooses which tool to call, and may choose wrongly or invent one |
| Inputs are typed values | Inputs are free text, and any retrieved document may contain instructions aimed at the model |
| The same input gives the same result | The same input can give different wording, different tool choices and different failures |
| A test passes or fails | A behaviour has a pass *rate*, which depends on the model, the prompt and the day |
| Failure is an error code | Failure may be a fluent, wrong answer with no error at all |
| Latency is a property of your code | Latency and availability depend on a provider's load (a model that is overloaded answers 503 or takes a minute) |

## 2. What must stay deterministic

E2A fixes these outside the model, and the projects test them.

1. **Authorization and tenancy.** Identity is established at ingress and carried through. The model never decides whether a caller may act, and a tenant's policy book is applied by code.
2. **Business invariants.** A proposal the policy does not allow is never offered, whatever the model said (the assistant's tests: a proposal above the limit is never offered; policy checks every drafted proposal).
3. **State mutation.** Only a governed action mutates state, and only after a human approval where the policy requires one. A decision taken before a restart is still final after it; an approval nobody answers expires and posts nothing.
4. **Evidence for what the model says.** Identifiers the model invents are dropped; answers are checked against the facts the tools returned, and redacted on the way out.
5. **Outcomes.** What happened is recorded by the system of record, not by the model's description of it.
6. **Audit and replay.** A correlation id ties the request, the tool calls, the model call and the outcome.

## 3. What the model is allowed to do

The model reads, drafts and ranks. In the assistant and the reconciliation engine it proposes an explanation, a settlement or a write-off, and deterministic rules and a person decide. The model's answer is parsed and checked; an unreadable answer falls back to a safe deterministic path (the reconciliation flow tests include "invalid model output falls back to remittance").

One design decision shows the principle: **intent is read by rules first** (`sure_intent`), and the model is asked only when the rules are unsure. Measured on the assistant, a plain request then makes one model call instead of two, and uses 764 to 959 tokens, 23 to 30% fewer than asking the model for the intent. The deterministic path is cheaper, faster and repeatable, so it is the default and the model is the exception.

## 4. How the probabilistic part is evaluated

You cannot unit-test a distribution, so E2A evaluates it as one.

- **Golden and red-team sets** are generated with the service, and a **release gate** (`ProjectReleaseGate`) fails the build when a case fails: a request taking the wrong route, an injection having a material effect, a card number in an answer.
- **Fact-based scorers** replace "does it sound right": a case passes when the facts in the answer match what the tools returned.
- **Multiple trials** per scenario, because a single run says little about a model.

Results from the assistant's scenarios on its own synthetic data (5 trials each, in the [evaluation report](https://github.com/subhamviky/enterprise-finance-genai-assistant/blob/main/docs/EVALUATION_REPORT.md)): Gemini 3.5 Flash Lite passed 30 of 30 on six scenarios. Gemma 4 26B passed 30 of 35; on the investigation scenario it exceeded the assistant's latency limit and the assistant fell back, safely, with no wrong fact stated. Gemma 4 31B was not evaluated because the provider's model was overloaded when it was probed. These are comparisons on a small synthetic set, not a ranking of the models.

## 5. Established responsibilities and their agentic extensions

An LLM-driven system extends familiar engineering responsibilities and adds new ones: remote invocation becomes model invocation, queries become retrieval, operations become tools, orchestration becomes agent workflows, regression tests gain evaluations. The mapping, with what is genuinely new in each row, is in [document 4, section 4](04-production-engineering-transferability.md#4-agentic-ai-extends-the-same-responsibilities). Evaluations extend conventional unit, integration and contract tests; they do not replace them.

## 6. What this does not claim

- That an agent is safe because rules surround it. The rules bound what an agent can *do*; they do not make what it *says* correct, which is why answers are checked against tool facts and the gate keeps red-team cases.
- That the evaluation covers real customers, real data or adversaries beyond the written red-team set.
- That model behaviour is stable. It changes with the model version and with provider load, which is why the evaluation is a script that can be rerun and the results carry a date.
