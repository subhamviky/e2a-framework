# ADR 0011: e2a-java is versioned equal to the E2A tag

- **Status:** Accepted; not followed since v1.25.0 (see the note)
- **Date:** v1.9.1
- **Deciders:** repository owner

## Context

A generated Java service builds against `e2a-java` from the tag of the same number; v1.9.0 had left it at 1.8.0.

## Options considered

A) Independent versions. B) The Java library's version equals the E2A tag.

## Decision

B.

## Consequences

**Note (29 December 2026).** Since v1.25.0 a release without Java changes leaves e2a-java at its number: 1.24.0 went with the tags `v1.24.0` to `v1.27.0`, 1.25.0 goes with `v1.28.0`. A consumer builds from the E2A tag and names the version in the poms of that tag. No record replaces this one yet.

A consumer pins one number. Java is built and tested in CI (`mvn verify` for core, cqrs, identity, spring-jpa and test modules).
