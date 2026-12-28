# ADR 0015: A chat turn is reserved before the model runs, and stored whole

- **Status:** Accepted
- **Date:** 2026-12-28
- **Deciders:** repository owner

## Context

E2A had a versioned `ConversationStore`, but each application joined it to its workflow by itself. The orchestration package blocks a second turn only inside one process. The finance assistant reserves a turn in the store. A store entry held one text, so tool calls and results were lost, and a list with one entry for each message can end between a call and its result. Providers refuse such a history. `BaseMemoryManager` had no implementation.

## Options considered

A) A new session table and session manager with one row for each message. B) Leave it to the applications. C) Extend the existing store entry to hold a whole turn, and add one function that reserves, runs and closes a turn.

## Decision

C. `run_turn()` appends a reservation with compare-and-append before any model call, and appends the whole turn after it. The turn gives the workflow its idempotency key. `clean_turn()` checks the pairs and redacts every text and number, and every store calls it. `SlidingWindowMemory` counts turns, with one setting.

## Consequences

- A turn takes two entries. At the Firestore limit of 128 entries, a conversation holds 64 turns.
- A stopped process leaves an open turn. The application decides when to close it, because only it can check the effect of the workflow.
- `provider_data` is not stored: it is opaque, so it cannot be redacted. A provider needs it only within a turn.
- The history stays out of the checkpoint and out of the request's fingerprint. A step after an approval does not see it.
- Text entries of earlier versions stay readable, and are not given to the model by `history_messages()`.
- Changing a proposal while approving it is not supported. Reject it with a reason and ask again.
- Java has neither a conversation store nor `resume()`. This decision covers Python only.
