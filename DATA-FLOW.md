# Stika — Data Flow

This document describes the data that flows through Stika and the
transformations applied to it. It is written from a functional point of view:
a small number of immutable value types, a pipeline of pure functions over
them, and effects pushed to the edges (Git, subprocesses, files, tracking).

## 1. Input data

Everything Stika needs is *declared* in the skill repository or given on the
command line. Inputs are read once, validated into immutable values, and never
mutated afterwards.

| Input | Where it lives | Value type (immutable) | Shape |
|---|---|---|---|
| Skill | `SKILL.md` + resources at a Git ref | `SkillDocument(root, metadata)` | name, description, files |
| Harness profile | `.stika/config.toml` | `HarnessProfile` | command, model, timeout, network, allowed_env, guix |
| Tool environment | `.stika/guix/{channels,manifest}.scm` | `GuixSpec` | pinned channels + manifest → `environment_digest` |
| Eval set | `.stika/evals/<suite>.yaml` | `EvalSuite(id, primary_metric, direction, cases, gates)` | `EvalCase(id, prompt, graders, repetitions, fixtures, artifacts)`, grader = `{id, type, ...params}` |
| Task fixtures | `<fixtures>/` under the experiment root | directory tree | read-only task inputs, copied into each workspace |
| Hypothesis | `.stika/hypotheses/<slug>.toml` | `HypothesisRecord(slug, statement, branch, base_branch, base_revision)` | one line of expected effect + lineage |
| Refs | CLI (`--baseline`, `--candidate`) | `str` → resolved `Commit` or `worktree` | which two skill states to compare |
| Verdict | CLI (`conclude kept\|discarded\|inconclusive`) | `Result` | human decision |

Two contracts cross the process boundary and are therefore *data formats*
rather than Python types:

- **Harness request/response** (JSON lines on stdin/stdout, protocol v2):
  `HarnessRequest{protocol_version, schema_version, run_id, role, skill_root, prompt, model, metadata, workspace?, artifacts[]}` →
  `trace*`, `artifact*`, exactly one `result{output, metrics, usage, artifacts, traces}`.
  `usage` carries the universal secondary metrics (`cost`, `tokens` or
  `input_tokens`+`output_tokens`); latency is measured by Stika around the process.
  `workspace` and `artifacts` are present only for cases that declare artifacts.
- **Scorecard** (JSON, schema v4) and **experiment log row** (TSV) — the outputs
  that are committed and read back by `conclude` and `log`.
- **Retained evidence** (files under `.git/stika/runs/<experiment_id>/`) — the
  artifacts, raw output and `run.json` behind each case-repetition. Local,
  untracked, never summarized into the scorecard beyond names and counts.

## 2. The pipeline

Read `→` as a pure function unless marked `⚡` (effect).

```text
                  ┌─────────────────── per case × repetition ───────────────────┐
Suite, Ref ⚡checkout │ ⚡workspace(fixtures) → ⚡run(harness) → ⚡collect(artifacts) │ → aggregate → Metrics
                  │              Execution → grade → CaseResult                 │
                  └────────────────────────────────────────────────────────────┘

(Metrics_baseline, Metrics_candidate, Suite, Provenance) → Scorecard          ⚡write file
(Scorecard, Result)                                       → ExperimentRow      ⚡append TSV
(Scorecard, Gates)                                        → GateReport         ⚡commit
```

Step by step:

1. **load** `⚡` — `Path → EvalSuite`, `Path → StikaConfig`, `Path → HypothesisRecord`.
   Parsing and validation only; produce values or raise.
2. **checkout** `⚡` — `(Repo, Ref) → SkillRoot` (a detached worktree, or the
   working tree for `worktree`). Two of these: baseline and candidate.
3. **plan** — `EvalSuite → [(Case, repetition)]`. Pure enumeration.
4. **validate** — `(EvalSuite, root, judge?, workspaces?) → ok | error`. Grader
   kinds, parameters, executables, fixture directories and judge configuration
   are checked before any agent runs, so a setup failure never masquerades as a
   low score.
5. **workspace** `⚡` — `(Case, repetition) → TaskWorkspace`. A fresh temporary
   directory seeded from the case's fixtures, one per side/case/repetition.
   Deleted after `collect`; the skill source is never writable.
6. **run** `⚡` — `(HarnessProfile, GuixSpec?, SkillRoot, TaskWorkspace?, Case) → HarnessExecution`.
   The only place a model/agent is invoked. Same profile, same env, both sides.
7. **collect** `⚡` — `TaskWorkspace → (produced, missing)`. Declared artifacts are
   copied into the retention directory before grading, so what is preserved is
   the agent's output rather than anything a grader left behind.
8. **grade** — `(HarnessExecution | error, Case, GraderContext, Judge?) → CaseResult`.
   Deterministic graders are functions of `(output, grader, context)`, where the
   context carries the workspace and the experiment root. A crashed run maps to
   all-zero scores with `status = run_failed`; a grader that cannot produce a
   score maps to `status = grader_failed`. LLM/human graders are effects hidden
   behind the `Judge` callable.
9. **aggregate** — `[CaseResult] → Metrics`: a fold over repetitions, then over
   cases, so each case weighs the same. Per grader id, `overall`, and the
   universal secondaries (`cost` sum, `tokens` sum, `latency_seconds` mean,
   `crash_rate`, `invalid_rate`). `grader_failed` results are excluded from
   every score denominator.
10. **compare** — `(Metrics_b, Metrics_c, EvalSuite) → {baseline, candidate, delta, primary}`.
   With complete measurements, `direction` determines `primary.improved`. A grader failure leaves quality-score deltas and `primary.improved` null.
11. **scorecard** — `(comparison, cases, validity, gates, Provenance) → Scorecard`.
   Provenance is a plain mapping assembled by the CLI (hypothesis, refs,
   resolved commits, source digest, env digest, harness, model, timestamp).
   Deterministic given its inputs; contains no prompts or outputs.
12. **verify** — `(Scorecard, EvalSuite, current source digest, HEAD) → ok | error`.
   Freshness is a pure predicate over the scorecard's provenance and the
   current state.
13. **row** — `(Scorecard, Result, path) → ExperimentRow`. Pure projection.
14. **gate** — `(Scorecard, Gates) → GateReport`. Pure.
15. **record** `⚡` — append the row, stage explicit paths, commit with
    trailers. Kept additionally stages the skill diff.

The two entry points of ADR-003 do not change the pipeline; they change which
inputs exist first (a failing case vs. a fresh suite and baseline).

## 3. Where effects live

| Effect | Module | Boundary function |
|---|---|---|
| Git read/checkout/branch/commit | `git.py`, `cli._at_revision`, `promotion.promote` | returns paths/shas, never mutates values |
| Subprocess (harness, Guix) | `harness.execute_harness` | `(profile, request) → HarnessExecution` |
| File I/O (suite, config, scorecard, log, hypothesis) | `evaluation.load_suite`, `config`, `experiments` | load/save pairs around pure values |
| Task workspaces and artifact retention | `workspace.WorkspaceProvider` | a context manager yielding `TaskWorkspace`; cleanup is guaranteed |
| Tracking (local / MLflow) | `tracking` | write-only sink for `HarnessExecution` |
| Human input | `grade_human`, `conclude` confirmation | injected as callables |

The pure core is `models.py` (types) plus the grading/aggregation/scorecard
functions in `evaluation.py`, the gate functions in `promotion.py`, and the row
projection in `experiments.py`. It can be exercised in tests with lambdas as
runners and judges, which is how the test suite works today.

## 4. Invariants the flow relies on

- Same harness profile, model, and environment digest for both sides of an
  experiment; they are recorded, not merely assumed.
- Case results are keyed by `(case_id, repetition)`; aggregation never drops a
  case for performing badly (crashes are zeros, counted in `crash_rate`). It
  does drop case-repetitions that could not be measured, which are reported
  separately as `invalid_rate` and in the scorecard's `validity` block.
- Every case carries equal weight: repetitions are averaged before cases are,
  so the number of graders or repetitions cannot change what a metric means.
- A task workspace is writable and disposable; the skill source is neither.
  Fixtures come from the experiment root, so both sides get identical inputs.
- The scorecard is a function of (suite, results, provenance); re-running the
  same inputs yields the same card except for `timestamp` and latency.
- The log is append-only; a row is a projection of a scorecard plus a
  human verdict — the scorecard remains the source of truth.
- Nothing in the committed artefacts contains prompts, outputs, or secrets;
  raw traces live only in the local tracking store.

## 5. Where the code still deviates (and the intended direction)

- `evaluate_suite` still interleaves *run* and *grade* inside one loop
  (`_run_case`), though the two failure paths are now distinguished by
  `CaseResult.status`. The cleaner shape remains
  `plan → map run → map grade → fold aggregate`, with `run` returning
  `Execution | Failure` explicitly so grading is a total function.
- `cli._evaluate` mixes checkout, provenance assembly, running, and writing.
  Splitting it into `provenance(...)`, `experiment(suite, run_b, run_c)`, and
  `save(card)` would make the experiment step reusable outside the CLI (e.g.
  for an agent-driven loop later).
- Secondary metrics depend on adapters emitting `usage`; adapters that do not
  produce zeros, which is honest but silent. Adapters should emit whatever
  usage they can (the Codex adapter reads it from `turn.completed`). Partial
  usage coverage is not yet represented as *unknown* rather than zero.
- `conclude` records `candidate_commit = worktree` when the candidate was the
  working tree; the resulting commit is only in Git. Back-filling the row
  after the commit would close that gap.

Keeping to this shape is what "simple core, highly adaptable" means in
practice: adaptability enters through data (suite, graders, profile), not
through new control flow.
