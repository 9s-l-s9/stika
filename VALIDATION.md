# Validation Record

## Real skill improvement run

Stika was exercised against the user-authored `guix-packaging` Agent Skill in an isolated Git repository at `validation/guix-packaging-repo`. The original skill repository was not modified.

- Evaluation: `harness-portability`
- Baseline: `f6f604856d1be354deb177f0c97e085c7240f3f0`
- Hypothesis branch: `stika/guix-packaging/portable-preflight`
- Hypothesis: replace an unconditional `claude-guix` relaunch assumption with a harness-neutral environment preflight while preserving the packaging workflow.
- Harness: offline `skill-snapshot`; no network, Guix invocation, container, or source build.
- Baseline overall score: `0.50`
- Candidate overall score: `1.00`
- Delta: `+0.50`
- Promotion gate: candidate overall `>= 0.80` — passed.
- Promotion commit: `c7b1b7ab1aa57919cf8f19975e523579e6f86917`

The committed scorecard is `.agents/skills/guix-packaging/.stika/scorecards/harness-portability.json` inside the isolated repository. It contains scores, case IDs, revisions, environment digest, harness/model labels, and timestamp, but no raw skill text or output.

**Note:** this recorded run predates ADR-003. It used scorecard schema 1 and the former pipeline commands, and its suite has no `primary_metric`. Under the current CLI it would need re-running as `stika hypothesis portable-preflight --expect ...`, `stika evaluate --suite harness-portability`, `stika conclude kept --suite harness-portability`, producing `.stika/scorecards/harness-portability/portable-preflight-<commit7>.json`, a row in `.stika/experiments.tsv`, and a hypothesis record.

## Safety constraints verified

- Stika-managed Guix executions use a per-user exclusive lock.
- Guix commands include `--max-jobs=0 --no-offload`; substitutes are allowed, source builds are not.
- Codex profiles default to read-only and ephemeral execution.
- Private skill content was not sent to Codex during this validation; the attempted external run was rejected and replaced with the offline harness.

## Task-workspace and artifact increment (2026-09-09)

This increment added task workspaces, artifact grading, the failure taxonomy,
and the `ml-system-diagrams` reference example. What was actually verified:

- **Automated tests.** 133 tests pass, including `tests/test_workspace.py`,
  which covers workspace isolation, fixture reset, absence of cross-case state,
  artifact retention surviving workspace cleanup, path-traversal refusal, the
  three-way failure taxonomy, case-equal weighting, and an end-to-end artifact
  experiment through the CLI. The example's own graders pass 46 tests against a
  real `d2` v0.7.1.
- **End-to-end pipeline.** The `ml-system-diagrams` development suite was run
  through `stika hypothesis` and `stika evaluate` in a throwaway Git repository
  using the `fixture` harness, which writes nothing. All five cases scored
  `semantics = 0` with `crash_rate = 0` and `invalid_rate = 0`: the command
  graders ran, correctly reported a missing diagram as a task failure, and
  reported no measurement failure. `stika evidence` listed each case with its
  missing artifacts. This verifies the plumbing, not any model's ability.
- **Grader defect detection.** Verified offline against the hand-authored
  corpus in `examples/ml-system-diagrams/evals/recordings/`, which pairs each
  case with a diagram that renders perfectly and carries one planted semantic
  defect. See that directory's README for the measured scores.

### Not verified

- **No behavioural study has been run.** No real agent has been measured on
  this or any suite. The `claude` and `claude-no-skill` harness profiles are
  implemented and their command construction is unit-tested, but no billed
  agent turn has been executed, so nothing here is evidence about how well any
  model performs the diagramming task.
- The `--no-skill` control condition strips the skill from the prompt but
  cannot by itself prevent the Claude Code CLI from discovering skills from the
  user's configuration; the faithful control needs
  `--claude-arg --disable-slash-commands`. This limitation is documented in the
  adapter rather than papered over.
- Guix-containerized runs with a separate task workspace are implemented
  (workspace read-write, skill exposed read-only) and unit-tested at the
  command-construction level, but have not been executed against a real Guix
  container.

## Automated verification

Run from the Stika repository:

```sh
python3 -m pytest -q                                            # 133 tests
python3 -m pytest -q examples/ml-system-diagrams/graders/       # 46 tests, needs d2
python3 -m compileall -q src tests examples
```
