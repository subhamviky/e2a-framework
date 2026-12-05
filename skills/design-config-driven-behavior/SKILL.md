---
name: design-config-driven-behavior
description: Decide what belongs in configuration versus code, and design how configuration is registered, resolved and kept safe. Use when someone adds a setting, an environment variable, a feature flag, a per-tenant override or a per-class default, or wonders whether behaviour should be configurable at all. Produces the list of configurable keys, their precedence, their scope and the keys that must not be overridable. Advisory only.
---

# Design configuration-driven behaviour

## When to use
- Adding a setting, environment variable, flag, profile or per-tenant or per-agent override.
- A base class or service keeps growing options and someone asks "should this be config?"
- Reviewing how settings are resolved, defaulted, validated or kept secret.

## When not to use
- Deciding what a base class owns: use `design-base-class-contract`.
- Deciding whether to abstract: use `decide-abstraction-boundary`.
- Managing secrets in a deployment. This skill decides what is secret and how it is handled in code, not how a vault is run.

## Procedure
1. **Test whether it is a value or a behaviour.** Configure values: sizes, limits, timeouts, model names, endpoints, switches between implementations that already exist. Do not configure logic. If changing the setting changes what the code means, it is a code change, reviewed and tested.
2. **Register every key in one place** with its type, default, environment variable name, whether it is secret, and a description. A key not in the registry is an error, not a silent default. This is what keeps configuration from spreading through the code.
3. **Fix the precedence and document it.** One chain, the same everywhere: an explicit argument at the call, then the request's configuration, then the environment, then a profile, then the default. Surprises in precedence are the main source of configuration bugs.
4. **Offer scope only where it helps.** A per-class or per-tenant default is useful for behaviours that really differ. Apply scopes in a fixed order, the more specific last.
5. **Mark the keys that must not be overridden.** Identity, tenant, correlation id, the stores that make a request safe, and anything that guards the request itself must not be changed by a scope or by caller input.
6. **Keep secrets out of values.** A secret is declared and referenced, never copied into a default, a log, a manifest or a profile file. Redact on output.
7. **Validate early and fail closed.** Check types and ranges when configuration is loaded, and refuse unknown or conflicting keys at start-up, not at the first request.
8. **Test the chain.** One test per level of precedence, one for an unknown key, one for a key that must not be overridden, and one that proves a secret never appears in output.

## Boundaries
- Configuration is not a place to put business rules or authorization. A limit that the business must be able to defend belongs in a policy with an owner and a test, referenced by the setting.
- Do not copy real values, limits or thresholds into the skill's output; refer to the registry or policy that owns them.
- This skill designs and reviews. It changes no settings and holds no credentials.

## References
- [Configuration reference](../../docs/config_reference.md)
- The central registry, the precedence chain, scoped overlays and the keys that scopes may not change: [`reference/e2a/config.py`](../../reference/e2a/config.py)
- [A2C declarations: settings, secrets and contracts](https://github.com/subhamviky/a2c-framework/blob/main/docs/A2C_FRAMEWORK_REFERENCE.md#9-declarations-and-upgrades-v12)
- [Explicit, request-scoped execution context](../../README.md#44-explicit-request-scoped-execution-context)

## Evidence
Proposed skill behavior (unvalidated). The guidance rests on E2A's documented configuration registry and its tests in this repository; an initial activation check on one host and model has been run (see [the evaluation](../EVALUATION.md)), but the quality of the advice has not been validated.

Example prompts that should activate it: "Should this retry count be a setting?"; "How should per-tenant overrides work without letting a tenant change its own identity?" Prompts that should not: "Which cloud region should we use?"; "Review this SQL."
