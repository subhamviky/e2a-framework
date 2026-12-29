# ADR 0011: e2a-java is versioned equal to the E2A tag

- **Status:** Accepted
- **Date:** v1.9.1
- **Deciders:** repository owner

## Context

A generated Java service builds against `e2a-java` from the tag of the same number; v1.9.0 had left it at 1.8.0.

## Options considered

A) Independent versions. B) The Java library's version equals the E2A tag.

## Decision

B.

## Consequences

**Note (29 December 2026).** Several tags between v1.12.0 and v1.27.0 kept an older Java number, for example 1.24.0 with `v1.25.0` to `v1.27.0`. From v1.28.0 the numbers are equal again, and a release that changes no Java code also raises it.

A consumer pins one number. Java is built and tested in CI (`mvn verify` for core, cqrs, identity, spring-jpa and test modules).
