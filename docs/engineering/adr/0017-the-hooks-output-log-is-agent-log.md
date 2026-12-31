# ADR 0017: The hooks' output log is `agent_log`, with the old name accepted for one release

- **Status:** Accepted
- **Date:** 2026-12-31
- **Deciders:** repository owner

## Context

Agent and workflow hooks received the run's output log as `messages`. The same word names the prompt sent to a model, returned by `_build_messages` and received by `_dispatch_upstream_call`. The [coding standard](../../coding-standard.md) asks for names that show the role of a value. E2A finds hook parameters by name, so a rename alone would break every hook that uses the old one.

## Options considered

- Keep `messages` and document the two meanings.
- Rename at once. Rejected: every existing agent would fail at its first run.
- Rename, accept both names for one release and warn on the old one.

## Decision

Hooks are offered `agent_log`. A parameter named `messages` still receives the log until the next minor release, with a `DeprecationWarning` that names the hook. The base hooks also accept the old keyword, so an override that calls `super()` keeps working. The prompt keeps the name `messages`. Governance stages are called by position and are not changed.

## Consequences

Projects rename the parameter at their next core upgrade. The release that removes the alias says so in its changelog.
