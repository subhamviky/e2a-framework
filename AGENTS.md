# Agent guide: e2a-framework

For coding agents and new contributors. This file is a map. It links to the authoritative documents and does not repeat them.

## What this repository is
The `e2a` package (in `reference/`), the cloud adapters (`adapters/`) and the Java runtime (`java/`). Services and A2C pin it to a release tag, so a change here reaches them only through a release.

## Where the truth lives
| Question | Authoritative document |
|---|---|
| Which principles hold, and what enforces them? | [docs/constitution.md](docs/constitution.md) |
| How is code written? | [docs/coding-standard.md](docs/coding-standard.md) |
| How is it designed? | [docs/design/](docs/design/) |
| Why was it built this way? | [docs/engineering/adr/](docs/engineering/adr/) |
| Settings | [docs/config_reference.md](docs/config_reference.md) |

If documents disagree, say so in your change and fix the documentation; do not pick silently.

## How code is written here
Full standard: [docs/coding-standard.md](docs/coding-standard.md).

State
- Pass request data through parameters: `ctx` (read-only) and a typed state. Never store it on `self`.
- `self` holds only what belongs to the class for its whole life: clients, stores, limits, settings, locks.
- Return one result. If a method handles several items, return `data`, `failed_keys` and `messages`.
- At most five parameters besides `self` and `ctx`. Above that, use a typed state or a frozen dataclass.
- Never rename an E2A hook parameter, a state field, or a stored or public name.

Names
- keys: `order_keys` | table: `order_list` | table by key: `orders_by_key`
- structure: `order_state` or `order` | changed by the method: `order_draft` | context: `ctx`
- output: `result.data`, `result.failed_keys`, `result.messages`
- local: `total_amount` | class-wide: `self._limits` | constant: `MAX_ITEMS`
- No single letters or generic names such as `data`, `raw` or `item` for parameters.

Working order
1. Read the requirement or invariant. If behaviour changes, change that text first and get it agreed.
2. Write the code and the test.
3. Update the README, design documents and changelog.
4. Run the verify commands below.

Existing code: apply this to what you add or change. Do not rename other code on the way.

## Verify before you finish
```bash
pip install ".[test]"
python -m pytest -q tests                                   # every smoke script, against the installed package
python -m e2a.conformance --strict --quiet reference/e2a $(ls reference/*.py | grep -v "smoke_test\|e2a_base.py")
mvn -B -f java/pom.xml verify                               # if you touched java/
```
Install again after a change: the tests import the installed package, not the checkout. Adapter tests need the emulators started in [ci.yml](.github/workflows/ci.yml).

## Releases
A person creates tags and releases. See the [release process](docs/engineering/operations/release-process.md). Do not change a version or a published changelog entry on the way.
