# ADR 0016: Request data travels as state, with one naming convention a project can replace

- **Status:** Accepted
- **Date:** 2026-12-31
- **Deciders:** repository owner

## Context

The framework and the services built on it have long-lived instances that serve many requests. Request data kept on `self` can mix two requests. Names such as `data`, `items` or `p` do not say what role a value has. Stored and public names cannot change, because fingerprints, idempotency keys, open approvals and checkpoints depend on them. E2A finds hook parameters by name.

## Options considered

- Leave each repository to its own habits.
- A principle in the constitution. Rejected for now: no test enforces it.
- A written standard with a per-project convention file, checked on changed code only.
- Rewrite all existing code to the standard. Rejected: a large change with risk and no change of behaviour.

## Decision

One [coding standard](../../coding-standard.md): spec first, request data passed as state, complete types, and names that show the role of a value. Each project states its names in `coding_convention.toml`, with `e2a-default` as the default. A checker in a2c-framework reports findings in changed code and only warns unless the project chooses to block.

## Consequences

New and changed code reads alike across the family. Existing code keeps its old names until it is changed for another reason. The checker covers Python only; Java is reviewed by people. Whether a principle joins the constitution is decided when a test can enforce it.
