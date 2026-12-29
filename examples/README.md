# Examples

The runnable examples are in [`reference/`](../reference). They run offline and need no key. Install the package first: `pip install .` from the repository root.

| Example | Run | Shows |
|---|---|---|
| [First agent](../README.md#a-first-agent-in-one-call-v1200-experimental) | copy it from the README | `create_governed_agent` with a simulated model |
| [`billing_chat.py`](../reference/billing_chat.py) | `python reference/billing_chat.py` | a chat with memory, a proposal, an approval and one posting |
| [`smoke_test_concurrency.py`](../reference/smoke_test_concurrency.py) | `python reference/smoke_test_concurrency.py` | claims, leases, admission and cancellation as races |
| [`smoke_test_cqrs_concurrency.py`](../reference/smoke_test_cqrs_concurrency.py) | `python reference/smoke_test_cqrs_concurrency.py` | the same for the CQRS profile |

Complete projects built on E2A are listed in the [README, Section 17](../README.md#17-from-architectural-spikes-to-completed-projects).
