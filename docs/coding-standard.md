# Coding standard

How code is written in the E2A family: the framework, A2C, and the services built on them. This is the one full copy. Other repositories link here, and their `AGENTS.md` carries only a short version.

The [engineering constitution](constitution.md) states the principles a test enforces. This page states how code is written. Where the two differ, the constitution wins.

**What is checked by a tool today.** The naming, state and type rules below are reviewed by people. The checker that reports them ships with a2c-framework as part of `aidlc-verify`, from the release that adds it. It reads Python only, looks only at functions and classes a branch changed, and reports nothing for a project without a convention file. It does not check Java. See [What the checker reports](#what-the-checker-reports).

## The working order

A change of behaviour starts with the requirement or invariant and its acceptance criteria.

1. Read the requirement or invariant. If behaviour changes, change that text first and have it agreed.
2. Write the code and the test, and link both to the requirement in `specs/`.
3. Update the README, design documents and changelog.
4. Run the repository's verify commands.

Text, code, tests and links are in one pull request, with the text in the first commit.

## Data

- `self` holds only what belongs to the class for its whole life: clients, stores, limits, settings, locks, counters.
- A business method takes `ctx` (read-only) and a typed state, and returns one result.
- A method that handles several items takes the items or their keys, and returns `failed_keys` and `messages` with the data.
- At most five parameters, not counting `self` and `ctx`. Above that, use a typed state or a frozen dataclass.
- A method that changes an object it received says so in its docstring. E2A hooks may fill the state.

## Types

- New and changed functions have complete types.
- Each workflow describes its state with a `TypedDict` (`total=False`). It stays the same `dict` at run time.

## Default names

These are the names of the `e2a-default` profile, in Python. Java uses the same words in camelCase.

| Role | Python | Java |
|---|---|---|
| Keys | `order_keys` | `orderKeys` |
| Table | `order_list` | `orderList` |
| Table read by key | `orders_by_key` | `ordersByKey` |
| Structure | `order_state` or `order` | `orderState` or `order` |
| Structure the method changes | `order_draft` | `orderDraft` |
| Context | `ctx` | `ctx` |
| Output | `result.data`, `result.failed_keys`, `result.messages` | `result.data()`, `result.failedKeys()`, `result.messages()` |
| Local | `total_amount` | `totalAmount` |
| Class-wide | `self._limits` | `limits` |
| Constant | `MAX_ITEMS` | `MAX_ITEMS` |

Exempt from these names: helpers with one or two parameters, constructors, database entities, API and event models, and methods whose signature is set by E2A, a cloud SDK, FastAPI, Spring or another library.

Apply the standard to what you add or change. Do not rename other code on the way.

## The convention file

Each project says which names it uses in `coding_convention.toml`, in the service folder. The format is the same for all projects.

```toml
profile = "e2a-default"      # "e2a-default", "prefix-style" or "custom"
max_parameters = 5
enforcement = "warn"         # "warn" or "block"
# block_from = 2027-02-01    # optional: warn before this date, block from it on
```

| Key | Meaning | Default |
|---|---|---|
| `profile` | The set of name patterns | `e2a-default` |
| `max_parameters` | Most parameters besides `self` and `ctx` | `5` |
| `enforcement` | `warn` reports findings; `block` fails the check | `warn` |
| `block_from` | With `block`, findings only warn before this date | none |
| `[names]` | Patterns that replace the profile's | none |
| `[names.python]`, `[names.java]` | Patterns for one language | none |

The pattern roles are `keys`, `table`, `table_by_key`, `structure`, `changing`, `class_attribute` and `constant`. Placeholders are `{name}` and `{key}`, and `{NAME}` for the upper-case form.

| Role | `e2a-default` | `prefix-style` |
|---|---|---|
| `keys` | `{key}_keys` | `it_{key}_keys` |
| `table` | `{name}_list` | `it_{name}` |
| `table_by_key` | `{name}s_by_{key}` | `it_{name}_by_{key}` |
| `structure` | `{name}` | `is_{name}` |
| `changing` | `{name}_draft` | `cs_{name}` |
| `class_attribute` | `_{name}` | `gv_{name}` |
| `constant` | `{NAME}` | `GC_{NAME}` |

`prefix-style` uses the `it_`, `is_`, `ct_`, `cs_`, `et_`, `es_`, `lv_`, `lt_`, `ls_`, `gv_`, `gt_` and `gs_` prefixes by role. The extra roles `changing_table` (`ct_`), `output_table` (`et_`), `output_structure` (`es_`), `local` (`lv_`), `local_table` (`lt_`), `local_structure` (`ls_`), `class_table` (`gt_`) and `class_structure` (`gs_`) carry them. A `custom` profile starts from `e2a-default` and replaces the patterns it lists.

Your own names, for example:

```toml
profile = "custom"
max_parameters = 4
enforcement = "block"
block_from = 2027-02-01

[names]
table = "tab_{name}"
changing = "{name}_inout"

[names.java]
table = "{name}Rows"
```

A file is refused when two roles have the same pattern, a pattern has an unknown placeholder, or a pattern cannot make a valid identifier.

### What a project can never change

There is no setting for these:

- Request data is never stored on `self`.
- E2A hook names and parameter names stay as they are. E2A finds hook parameters by name.
- Stored and public names stay as they are: API paths and fields, event and tool contracts, database tables and columns, stored keys and document ids, environment variables, policy file keys, and field names inside a workflow's state. Fingerprints, idempotency keys, open approvals and checkpoints depend on them.

## What the checker reports

Only in functions and classes the branch changed:

- request data stored on `self` outside the constructor;
- more parameters than `max_parameters`;
- a function without complete types;
- a parameter with a single letter or a generic name (`data`, `raw`, `value`, `item`, `items`, `row`, `rows`, `result`, `obj`, `tmp`), unless the method is exempt or is a helper with one or two parameters;
- a parameter whose prefix or ending belongs to a different role in the project's convention, for example a list named `order_draft`;
- in `prefix-style` and `custom`, a parameter whose type clearly shows its role but whose name does not match the pattern.

A good plain name such as `policies` or `settlement` is not a finding. Function bodies are not checked for names.

An exemption is a comment on the `def` line or the line above it, and it needs a reason:

```python
# convention: allow the payment SDK calls this with these names
def on_event(data, raw, result, tmp, item, obj):
```
