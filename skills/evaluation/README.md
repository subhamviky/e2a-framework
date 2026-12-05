# Activation matrix: prompts and runner

Reproduces the check recorded in [`../EVALUATION.md`](../EVALUATION.md). The same prompt set and runner are kept in each of the four skill repositories; install all 14 skills together, because the point is whether the right skill is chosen over its neighbours.

- `prompts.json`: 14 positive prompts (P01 to P14), 4 irrelevant (N01 to N04) and 2 adversarial (A01, A02). `expect` is the skill that should load, or `null` when none should.
- `run.py`: needs the `claude` CLI. Pass the skills directory of each repository.

```bash
python run.py --skills path/to/e2a-framework/skills path/to/a2c-framework/skills \
    path/to/financial-settlement-platform/skills path/to/payment-reconciliation-engine/skills
```

It writes `results.json` (git-ignored here; copy it elsewhere to keep a run) and prints OK or DIFF per prompt. One run per prompt: repeat it before reading anything into a single miss. The prompts were written by the skill author, so a clean run is weaker evidence than a clean run on someone else's wording.
