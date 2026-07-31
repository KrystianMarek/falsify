<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# falsify

Skills that prove your gates can fail.

A vendor-neutral repository of testing and verification agent skills. Every
skill gates its output behind a deterministic, machine-checkable filter
enforced by a script, never by the agent's judgement. An artifact is only
proposed once it has been proven that it can fail.

## The thesis

A gate that cannot fail is worse than no gate, because it buys confidence
without providing it. An unverified test that looks like a gate is the same
defect one level down.

arXiv:2602.07900 found that unconstrained agent test-writing has no measurable
effect on outcomes: across six strong LLMs on SWE-bench Verified, test-writing
frequency was the same for resolved and unresolved tasks, and the tests were
overwhelmingly observational ("value-revealing print statements") rather than
falsifying. The missing ingredient is not more tests, it is a filter that
proves each test can fail.

The core primitive is `mutant_probe`: inject a fault, prove the artifact fails.
Every skill in this suite reduces to it.

## Skills

| Skill | Purpose | Filter |
|-------|---------|--------|
| `mutation-harden` | Close mutation-testing survivors with verified kill-tests. | Mutant transitions `survived -> killed`. |
| `test-gate-audit` | Audit whether declared quality gates are actually enforced. | 14 vacuous-pass detectors; "can it fail?" needs evidence. |
| `fuzz-bootstrap` | Add coverage-guided fuzz harnesses for untrusted-input parsers. | Coverage must grow, crashes must reproduce. |
| `regression-witness` | Prove a bug-fix test fails on the parent commit and passes on the fix. | `git worktree` fail-to-pass execution. |
| `oracle-audit` | Find and repair or delete tests that cannot fail. | Per-test mutation attribution; deletion guarded on coverage. |
| `property-harden` | Write property-based tests proven to discriminate injected mutants. | Validity, non-vacuity, soundness, property-coverage, replayability. |
| `flake-triage` | Prove a test is flaky, classify why, quarantine without silencing. | Both outcomes observed; fix must not neuter the test. |
| `differential-bootstrap` | Build back-to-back harnesses comparing two implementations. | Baseline agreement plus injected-divergence sensitivity. |
| `compat-gate` | Add and validate breaking-change gates on public interfaces. | Gate must fail on a synthetic breaking change. |

## Portability

Every skill follows the [Agent Skills](https://agentskills.io/specification)
open standard. The same `SKILL.md` directory is consumed by:

Factory Droid, Claude Code, Cursor, OpenAI Codex, GitHub Copilot, Amp,
opencode, Gemini CLI, Windsurf/Devin, and Hermes (Nous Research).

No format transpiler is needed. One canonical `skills/` tree plus a committed
`.agents/skills/` symlink farm covers nine agents with zero build step.

## Install

### Factory Droid

```bash
droid plugin marketplace add https://github.com/KrystianMarek/falsify
droid plugin install falsify@falsify --scope user
```

### Claude Code

```bash
# Claude Code reads .claude-plugin/ which ships alongside .factory-plugin/
claude plugin marketplace add https://github.com/KrystianMarek/falsify
claude plugin install falsify@falsify
```

### Universal (Cursor, Codex, Copilot, Amp, opencode, Gemini CLI, Windsurf)

```bash
# Clone as a submodule or into your repo; .agents/skills/ is committed and ready
git submodule add https://github.com/KrystianMarek/falsify.git .falsify
ln -s ../.falsify/skills/mutation-harden .agents/skills/mutation-harden
# ...or use the installer:
curl -fsSL https://raw.githubusercontent.com/KrystianMarek/falsify/main/scripts/install.sh | sh
```

### GitHub Actions (consumer repos)

```yaml
- uses: KrystianMarek/falsify@v1
  with:
    skills: mutation-harden,regression-witness
    target: .agents/skills
```

### Hermes (Nous Research)

```bash
curl -fsSL https://raw.githubusercontent.com/KrystianMarek/falsify/main/scripts/install.sh | sh -s -- --agent hermes
# Then add to ~/.hermes/config.yaml:
# skills:
#   external_dirs:
#     - ~/.agents/skills
```

### Specific agent path

```bash
python3 scripts/skillsctl.py install --agent factory --scope user
python3 scripts/skillsctl.py install --agent claude --scope project
python3 scripts/skillsctl.py agents  # print the full path table
```

## Repository layout

```
falsify/
├── skills/                          # Canonical, spec-exact source of truth
│   ├── _shared/_falsify/            # Shared deterministic-filter primitives
│   ├── mutation-harden/
│   ├── test-gate-audit/
│   ├── fuzz-bootstrap/
│   ├── regression-witness/
│   ├── oracle-audit/
│   ├── property-harden/
│   ├── flake-triage/
│   ├── differential-bootstrap/
│   └── compat-gate/
├── .agents/skills/                  # Committed symlinks -> ../../skills/<n>
├── plugins/falsify/                 # Factory + Claude plugin package
│   ├── .factory-plugin/plugin.json
│   ├── .claude-plugin/plugin.json
│   └── skills/<n> -> ../../../skills/<n>
├── .factory-plugin/marketplace.json
├── .claude-plugin/marketplace.json
├── scripts/skillsctl.py             # vendor | link | check | install | lint | agents
├── scripts/install.sh               # curl | sh installer
├── action.yml                       # GitHub Action for consumer repos
├── tests/                           # Unit tests for _falsify
└── .github/workflows/validate.yml   # CI: skills-ref + drift gate + lint
```

## The shared library

`skills/_shared/_falsify/` contains the primitives every skill reuses:

| Module | Purpose |
|--------|---------|
| `probe.py` | `mutant_probe`: inject a fault, prove the artifact fails. The core abstraction. |
| `rerun.py` | N-consecutive-run plus reseeded-order flake check. |
| `engines.py` | Six mutation-engine result parsers, normalised to one vocabulary. |
| `proc.py` | Subprocess execution with uniform logging and timeout. |
| `verdict.py` | JSON verdict emission with exit-code contract (0 accepted, 1 rejected, 2 error). |
| `errors.py` | `FalsifyError` for environment failures that make a verdict impossible. |

The library is vendored into each skill's `scripts/_falsify/` so an installed
skill directory is self-contained regardless of how it was transported.

## Methodology

The skills are grounded in published state of the art:

- **Meta ACH / TestGen-LLM** (FSE 2025): mutation-guided test generation with
  verifiable boolean assurances. 73% engineer acceptance rate at Meta scale.
- **Atlassian Mutation Coverage AI Assistant** (Mar 2026): workflow-instruction
  artifact achieving 70% time savings.
- **Google OSS-Fuzz-Gen**: LLM-generated fuzz harnesses finding real
  vulnerabilities (26 including one in OpenSSL).
- **arXiv:2602.07900**: unconstrained agent test-writing has no measurable
  effect on outcomes. The assurance filter is what makes the difference.
- **arXiv:2307.04346** (Vikram et al.): validity, soundness, and
  property-coverage rubric for LLM-generated property-based tests. Automated
  soundness metric at 100% precision, 97% recall.
- **Atlassian Flakinator** (Dec 2025): 350M test executions/day, 21% of Jira
  frontend build failures flaky, over 150,000 developer hours/year wasted.
- **SWE-bench**: `FAIL_TO_PASS` / `PASS_TO_PASS` as the industry's de facto
  standard for "did this patch actually fix it."

## Non-goals

These are explicitly out of scope, with reasoning:

- **E2E/browser QA agents.** No deterministic filter is possible: the
  artifact's own flakiness is the pass/fail signal, which is the defect this
  suite exists to prevent.
- **LLM-as-judge gating.** TOGA and TOGLL document substantial incorrect-oracle
  rates. An LLM may propose, but execution decides. An LLM verdict is never the
  filter.
- **Record-replay test generation** (Keploy-style traffic capture). Produces
  vacuous "it did not 500" assertions at volume, which is the exact vacuous
  oracle this suite exists to prevent.
- **Test-suite minimisation by deletion.** The downside of a wrong deletion is
  permanent and invisible. `oracle-audit` covers the safe subset (tests that
  cannot fail at all).

## Prerequisites

Each skill documents its own prerequisites in `SKILL.md`. In general:

- `mutation-harden` requires a mutation-testing engine (mutmut, gremlins,
  Stryker, cargo-mutants, PIT, or a custom mutator).
- `fuzz-bootstrap` requires a fuzzing engine available in CI.
- `property-harden` requires a property-based testing library (Hypothesis,
  fast-check, proptest, rapid, jqwik).
- `compat-gate` requires a breaking-change diff tool for the target ecosystem.
- Others require only a test runner.

## License

Apache-2.0
