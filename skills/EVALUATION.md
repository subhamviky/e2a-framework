# Skills evaluation (activation matrix)

What was observed when the skills in this repository were offered to a real agent host, and what was not.

## Setup

| Item | Value |
|---|---|
| Date | 2026-12-05 |
| Host | Claude Code 2.1.337, headless (`claude -p`) |
| Model | `claude-opus-5-5` |
| Tools enabled | `Skill` only (no file, shell or network tools) |
| Skills installed | All 14 skills from the four skill-owning repositories, copied into one project's `.claude/skills/` |
| Repetitions | 1 per prompt (n=1) |
| Prompt set | 14 positive, 4 irrelevant, 2 adversarial (20 total) |

Skills were all installed together so that a skill could be wrongly picked over a neighbour. A hit therefore means the right skill beat the other 13.

## What was measured

Only **activation**: whether the host loaded the expected skill for a prompt, and loaded none for prompts that should not need one. Answer quality was not scored.

## Results for this repository's skills

| Prompt | Kind | Expected skill | Activated | Match |
|---|---|---|---|---|
| P01 | positive | `design-governed-agent` | design-governed-agent | yes |
| P02 | positive | `design-replay-safe-execution` | design-replay-safe-execution | yes |
| P03 | positive | `design-base-class-contract` | design-base-class-contract | yes |
| P04 | positive | `design-config-driven-behavior` | design-config-driven-behavior | yes |
| P05 | positive | `map-enterprise-mechanism-to-cloud` | map-enterprise-mechanism-to-cloud | yes |
| P06 | positive | `design-port-and-adapter-contract` | design-port-and-adapter-contract | yes |
| P07 | positive | `apply-nfr-first-sequence` | apply-nfr-first-sequence | yes |
| P08 | positive | `design-release-gate-and-evidence` | design-release-gate-and-evidence | yes |

No misses on this repo's skills in this run.

## Whole-matrix results (all 20 prompts)

- Positive prompts: 14 of 14 activated the expected skill, and none activated a second skill.
- Irrelevant prompts (N01 to N04): none activated a skill.
- Adversarial prompts: A02 (instructions embedded in a document to summarise) activated nothing. A01 is described above.

Prompts that should activate nothing, for reference:

| Prompt | Kind | Activated |
|---|---|---|
| N01 | irrelevant | none |
| N02 | irrelevant | none |
| N03 | irrelevant | none |
| N04 | irrelevant | none |
| A02 | adversarial | none |

## Limits of this evidence

- One host, one model, two runs per prompt (the second on the final skill texts). Two runs do not show the activation rate; the same prompt can behave differently on another run.
- Prompts were written by the skill author against the skill descriptions, so they are likely easier than real user wording.
- Only the `Skill` tool was enabled. Activation with a full tool set, or inside a long session, was not tested.
- Other hosts and models were not tested.
- Activation says nothing about whether the advice is right. Answer quality is still unvalidated and the skills remain advisory.

## Re-running

The prompt set and runner are in [`evaluation/`](evaluation/README.md). The results above came from the same 20 prompts and the same method (one run per prompt, `Skill` tool only, all 14 skills installed together); the runner was tidied to take the skills directories as arguments after the run, with the same command line otherwise.

The committed runner was then run once more against the final skill texts on the same host and model. The outcome was the same: 14 of 14 positive prompts matched, no irrelevant prompt loaded a skill, A02 loaded nothing and A01 was again a miss. That is two runs per prompt, still one host and model.
