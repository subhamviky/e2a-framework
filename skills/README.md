# Skills

Portable, read-only skills that explain how to design and review with E2A. Related skills in [`a2c-framework`](https://github.com/subhamviky/a2c-framework/tree/main/skills) cover abstraction decisions and architecture-to-implementation. Each skill is a folder with a `SKILL.md`
(the [Agent Skills format](https://agentskills.io/specification): `name`, `description`, then instructions).

| Skill | Use it to | Output |
|---|---|---|
| [`design-governed-agent`](design-governed-agent/SKILL.md) | design or review an agent or workflow so the model proposes and code authorizes, executes and confirms | responsibility map, contracts, governance stages, failure paths |
| [`design-replay-safe-execution`](design-replay-safe-execution/SKILL.md) | design or review a retriable operation or consumer | the invariant, the controls needed, a failure matrix |
| [`design-base-class-contract`](design-base-class-contract/SKILL.md) | design or review a base class and its hooks: what the base owns, what subclasses fill in | public entry points, protected hooks, rules, enforcement |
| [`design-config-driven-behavior`](design-config-driven-behavior/SKILL.md) | decide what is configuration versus code and how it resolves | configurable keys, precedence, scope, non-overridable keys |
| [`map-enterprise-mechanism-to-cloud`](map-enterprise-mechanism-to-cloud/SKILL.md) | map an enterprise-runtime mechanism to the cloud and show where the correspondence stops | a mapping, guarantee gaps, evidence needed |
| [`design-port-and-adapter-contract`](design-port-and-adapter-contract/SKILL.md) | design a portable port and what an adapter must prove | the port's guarantees, adapter obligations, contract tests, declared gaps |
| [`apply-nfr-first-sequence`](apply-nfr-first-sequence/SKILL.md) | plan so that NFRs are enforced and evidenced before business logic | NFR list with enforcement points, evidence and build order |
| [`design-release-gate-and-evidence`](design-release-gate-and-evidence/SKILL.md) | design a release gate and label the evidence honestly | gate stages, pass criteria, evidence kind, unsupported claims |

## What a skill is and is not here
- A skill is **procedural knowledge** for an agent or an engineer: when to apply it, what steps to follow, what to refuse, where the authority lives.
- It is **not** a control. Authorization, tenant identity, approval, claims, ledger rules and tool permissions stay in executable code and its tests. A skill cannot make an instruction non-bypassable.
- Skills here are advisory: they design and review, and never act on a system. They hold no credentials, call no services and ship no scripts.

## Evidence labels
Each skill says which kind of evidence stands behind it: documented implementation; CI, emulator or simulated evidence; reported live synthetic evidence; or **proposed skill behaviour (unvalidated)**. All skills are currently the last kind: an initial activation check has been run and is recorded in [EVALUATION.md](EVALUATION.md); the quality of the advice has not been validated.

## Install on Claude Code
Claude Code reads skills from `.claude/skills/<name>/SKILL.md` (project) or `~/.claude/skills/<name>/SKILL.md` (personal), not from a repository-root `skills/` folder. Keep this folder as the single source and link it:

```bash
mkdir -p ~/.claude/skills
for d in skills/*/; do ln -sfn "$(pwd)/$d" ~/.claude/skills/"$(basename "$d")"; done
```

Other hosts that follow the same format may need their own setting. Details differ by host and version; check its documentation.

## Checks
`python tools/validate_skills.py` verifies structure only: valid metadata, required sections, links that resolve, no secrets, no copied amounts. It runs in the test suite. It does not show that an agent activates or follows a skill.

Each `SKILL.md` has the sections: When to use, When not to use, Procedure, Boundaries, References, Evidence.

## Evaluation

Activation results from a first matrix run (n=1, one host and model) are in [EVALUATION.md](EVALUATION.md). Answer quality is still unvalidated.
