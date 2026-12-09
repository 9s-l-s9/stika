# stika

*Lojban · [/ˈstika/](https://www.lojban.org/publications/reference_grammar/chapter3.html) · [to adjust](https://vlasisku.lojban.org/stika)*

Test changes to your agent skills against a baseline. Define what better means,
inspect the evidence, and keep a history of what you learned.

![Git + Guix](https://img.shields.io/badge/foundation-Git_%2B_Guix-555555?style=flat-square)
![Prototype](https://img.shields.io/badge/status-v0.1_prototype-8a7040?style=flat-square)
![GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-555555?style=flat-square)

Stika is a CLI for hypothesis-driven engineering of [Agent Skills](https://agentskills.io).
Define the task and metrics, establish a baseline, then test a change as a hypothesis.

## What you can do

- **Compare changes under controlled conditions.** Run baseline and candidate
  against the same evaluation suite and task inputs, with a chosen harness and
  model. Pin tool environments with Guix and isolate each task workspace.
- **Define what better means.** Supply your own cases, graders, primary metric
  and gates. Compare quality alongside cost, tokens, latency and failure rates;
  inspect retained outputs and artifacts behind the scores.
- **Build a history of what you learned.** Record a hypothesis on a Git branch,
  conclude it as kept, discarded or inconclusive, and retain the evidence in an
  experiment log. A kept result commits the candidate with its sanitized evidence.

## How it fits together

```text
Git                     Guix                    Stika
source and hypotheses   tool environment        comparisons and evidence
                                                |
                                       versioned harness protocol
                                                |
                                           agent runtime
```

Stika's Python core defines the experiment contract. The skill repository owns
its cases, graders and metrics; a subprocess protocol connects the agent harness.
Git stores the improvement history, while raw outputs remain in local untracked
storage. Tracking defaults to local storage, with an optional MLflow backend.
See the [domain boundaries](ADR-002-v0.1-domain-boundaries.md) and
[experiment model](ADR-003-hypothesis-driven-model.md).

Stika is for developers maintaining agent workflows who want to make deliberate,
measured improvements. It is currently a v0.1 prototype: file formats and the
harness protocol may change. Pinned inputs and environments make experiments
more inspectable; model outputs can still vary between runs.

## The loop

```text
task & metric -> eval set -> baseline
        hypothesis -> experiment -> result (kept / discarded / inconclusive) -> experiment log
                                     kept -> promote
```

- **Hypothesis** — a Git branch `stika/<skill>/<hypothesis>` plus a one-line expected effect ("we expect X to improve Y").
- **Experiment** — the eval set run for baseline and candidate under the same harness, model, and environment.
- **Result** — kept, discarded, or inconclusive; every result is a row in the committed experiment log.
- **Conclude** — records kept, discarded, or inconclusive; `kept` commits the candidate with its sanitized evidence on the hypothesis branch. Stika never pushes or merges.
- **Channels** are small Git catalogs that point to independently maintained skill repositories.

Two entry points, one loop: error analysis on an existing skill (a failure becomes an eval case, then a hypothesis) or a new skill (define task and metric, build the eval set, establish a baseline, iterate). See [ADR-003](ADR-003-hypothesis-driven-model.md).

**Architecture goal: simple core, highly adaptable.** Stika owns the contract (case shape, grader kinds, metric name/direction, log format); everything skill-specific — task definition, cases, graders, primary metric, gates — is configuration in the skill repository.

## Install for development

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e .            # or: pip install -e ".[mlflow]" for the optional MLflow backend
pytest
```

Guix is required for isolated runs. PyYAML is the only Python dependency; MLflow is an optional extra (`pip install stika[mlflow]`). Installing Stika also installs the console scripts `stika-harness-fixture`, `stika-harness-skill-snapshot`, `stika-harness-replay`, `stika-harness-codex`, and `stika-harness-claude`; `stika init` writes these command names into `.stika/config.toml`, so they must be on `PATH` when running. The core validation and protocol tests do not make network or model API calls.

Stika serializes Guix environment creation across all local Stika processes and defaults to `--max-jobs=0 --no-offload`, which permits binary substitutes but disables source builds locally and on configured offload machines. If a substitute is unavailable, the run fails instead of compiling the dependency. These limits apply to Stika-managed runs; avoid launching separate raw `guix shell` commands for the same environment.

## Quick start with a local skill

Run these commands from a Git repository containing a standard `SKILL.md`:

```bash
stika init .                       # add --codex-model gpt-5.6-luna for a Codex harness profile
stika inspect .
stika run --prompt "Perform the task described by this skill"
stika hypothesis clearer-instructions --expect "clearer steps improve pass_rate"
# Edit the skill on the new stika/<skill>/clearer-instructions branch.
stika evaluate --suite smoke       # baseline defaults to the hypothesis base revision
stika conclude kept --suite smoke  # or: discarded | inconclusive
stika log
```

`stika init` creates `.stika/config.toml` (fixture harness by default, `[tracking] backend = "local"`), a Guix manifest/channel pin, and `evals/` and `scorecards/` directories. Review the generated harness command and the `allowed_env` list before running. Secret values are inherited by name and are never written to Stika configuration or scorecards.

- `stika hypothesis <slug> --expect "..."` creates the branch `stika/<skill>/<slug>` from `HEAD` (or `--base REF`) and records the statement, base branch, and base revision in `.stika/hypotheses/<slug>.toml` before anything runs.
- `stika evaluate --suite NAME` runs the suite for `--baseline` (default: the hypothesis base revision) and `--candidate` (default: `WORKTREE`) in isolated worktrees and writes `.stika/scorecards/<suite>/<hypothesis>-<commit7|worktree>.json`. Graders of kind `command` run on the host and are refused unless `--allow-command-graders` is given.
- `stika conclude kept|discarded|inconclusive --suite NAME` checks the latest scorecard for the current hypothesis (or `--scorecard PATH`) is fresh, appends a row to `.stika/experiments.tsv`, and commits on the hypothesis branch with `Stika-Hypothesis`, `Stika-Suite`, `Stika-Scorecard`, and `Stika-Result` trailers. `kept` shows the diff, reports the suite's advisory gates (`--override --override-reason` or interactive confirmation when they fail; `--yes` for non-interactive), and commits the skill changes together with the scorecard, log row, and hypothesis record. `discarded` and `inconclusive` commit only the records; the skill changes stay on the branch. Stika never merges or pushes.
- `stika evidence` lists the retained task outputs and artifacts for an experiment (`--experiment ID` from a scorecard's provenance, `--json` for machine-readable output). This is the local route from a score back to the file the agent actually produced; it does not require MLflow.
- `stika log` prints the experiment log (`--json` for machine-readable output).

## Evaluation suites and metrics

Suites live in `.stika/evals/<name>.yaml` (or `.json`):

```yaml
id: smoke
primary_metric: pass_rate      # a grader id used by at least one case, or "overall"
direction: higher              # optional; higher (default) or lower
gates:                         # optional, advisory
  - metric: pass_rate
    threshold: 0.8
cases:
  - id: greeting
    prompt: "Say hello"
    repetitions: 1
    graders:
      - id: pass_rate
        type: contains
        value: "hello"
```

Grader `type` is deterministic (`contains`, `not_contains`, `equals`, `regex`, `json`), `file` (checks a file in the task workspace), `command` (host-side, opt-in), `human`, or `llm_judge` (uses the configured `judge_harness`). Grader ids must be unique within a case.

### Task workspaces and artifacts

A case that expects the agent to *produce something* declares its inputs and its outputs:

```yaml
cases:
  - id: batch-scoring
    prompt: "Read system.md and draw the system. Write diagram.d2 and render diagram.svg."
    fixtures: evals/fixtures/batch-scoring   # copied into a fresh workspace
    artifacts: [diagram.d2, diagram.svg]     # expected outputs, relative to the workspace
    graders:
      - id: has_source
        type: file
        path: diagram.d2
        min_bytes: 40
      - id: semantics
        type: command
        scoring: json                        # the command prints {"score": 0.0..1.0}
        command: [python3, "{root}/graders/check_diagram.py",
                  "--workspace", "{workspace}", "--check", semantics]
```

Stika creates one fresh temporary workspace per side, case and repetition, copies the case's `fixtures` into it, and runs the harness there with that directory as its working directory. The skill source stays read-only and separate: an agent cannot edit the skill it is being measured on, and no case can leak state into the next. Fixtures are always read from the experiment root, never from either checkout, so both sides receive byte-identical task inputs.

After the run, declared `artifacts` are copied into a Git-local retention directory (`.git/stika/runs/<experiment_id>/<side>/<case>/<repetition>/`) together with the raw output and a `run.json` record — then the workspace is deleted. `stika evidence` lists what was kept; the scorecard records only the relative run path, never the raw material.

Command graders receive the agent's output on stdin, run with the workspace as their working directory, and can substitute `{workspace}`, `{root}` (the experiment root), `{case_id}` and `{repetition}` into their argv. With `scoring: json` the command must exit 0 and print a single JSON object with a finite `score` in `0..1`; anything else is treated as a *measurement* failure rather than a bad score. Grader scripts and expected results are resolved against `{root}` for both sides, so a candidate cannot change its own marking scheme mid-comparison.

### Metrics, weighting, and measurement failures

Every scorecard carries the universal secondary metrics measured by Stika: `cost` (sum of the harness `usage.cost`), `tokens` (sum of `usage.tokens`, or `usage.input_tokens` + `usage.output_tokens`), `latency_seconds` (mean wall-clock time per case-repetition, measured by Stika), `crash_rate` and `invalid_rate`.

Scores are averaged over a case's repetitions first, then over cases, so **every distinct case carries the same weight** regardless of how many graders or repetitions it has. `overall` is the mean over cases of each case's mean grader score. Adding a grader to one case, or repeating it twice, therefore does not silently change what the primary metric means.

Three outcomes are kept apart, because conflating them is the easiest way to publish a misleading experiment:

| Outcome | Meaning | Effect on the score |
|---|---|---|
| `passed` | the agent ran and every grader produced a score | counted |
| `crashed` | the agent crashed or timed out | scored `0.0`; counted in `crash_rate` |
| `invalid` | the *measurement* failed — a missing executable, an unreadable expectation file, a malformed grader response | **excluded from every denominator**; counted in `invalid_rate` |

The scorecard's `validity` block reports the number of unmeasured case-repetitions per side. If either side has a grader failure, schema v4 retains each side's measured averages and leaves quality-score deltas and `primary.improved` null. A measured tie has a delta of zero. An invalid case-repetition has an empty score map. If all measurements on one side fail, evaluation stops before writing a scorecard. The CLI warns, the experiment log leaves its delta cell empty, and a gate requiring a quality delta fails. Operational metrics such as `invalid_rate` still cover all runs. Most setup failures never get that far: suites, grader kinds and parameters, grader executables, fixture directories and judge configuration are all validated *before* any agent runs.

`.stika/experiments.tsv` is append-only, tab-separated, one row per conclusion, with columns `timestamp, hypothesis, branch, suite, primary_metric, direction, baseline, candidate, delta, cost, tokens, latency_seconds, crash_rate, invalid_rate, result, baseline_commit, candidate_commit, suite_digest, harness, model, scorecard, statement`.

## Channel manifest

A channel contains `channel.toml`:

```toml
version = 1
name = "example"

[[skills]]
id = "document-review"
git = "https://example.invalid/skills/document-review.git"
revision = "0123456789abcdef0123456789abcdef01234567"
subdirectory = "."
description = "Review structured documents"
```

Add and query it with:

```bash
stika channel add example https://example.invalid/stika-channel.git
stika channel update example
stika search document
stika install example:document-review ./document-review
```

Channel revisions and skill revisions are resolved to commits. Updating a channel does not silently update an already installed skill.

## Harness protocol

The configured harness receives one JSON request on stdin containing `protocol_version`, `schema_version`, `run_id`, `role`, `skill_root`, `prompt`, `model`, and metadata. Protocol version 2 adds two fields for artifact-producing cases: `workspace`, the absolute path of the writable task workspace the harness is started in, and `artifacts`, the relative paths the case expects it to produce there. Both are absent for text-only suites, so version 1 adapters keep working. It writes newline-delimited JSON events to stdout:

```json
{"type":"trace","name":"agent.start","attributes":{}}
{"type":"artifact","path":"result.txt","mime_type":"text/plain"}
{"type":"result","output":"...","metrics":{"quality":1.0},"usage":{"cost":0.01,"input_tokens":120,"output_tokens":40}}
```

Exactly one result event is required. `usage` may report `cost` and either `tokens` or `input_tokens` + `output_tokens`; Stika measures latency itself. Diagnostic output belongs on stderr.

| Adapter | Console script | Use |
|---|---|---|
| fixture | `stika-harness-fixture` | deterministic echo, for protocol tests |
| skill snapshot | `stika-harness-skill-snapshot` | offline structural checks; reads only `SKILL.md` |
| replay | `stika-harness-replay` | replays previously recorded runs and their artifacts, for grader development and offline CI |
| Codex | `stika-harness-codex` | real agent, wraps the user's `codex exec` |
| Claude Code | `stika-harness-claude` | real agent, wraps the user's `claude -p` |

The Codex adapter sends the task and skill-derived context to the service configured by the user's Codex installation. Use it only when that data is approved for external processing. For private/offline structural evaluations, `stika-harness-skill-snapshot` reads only `SKILL.md` locally and works with deterministic graders without network access.

For example, a Codex profile can select the efficient `gpt-5.6-luna` model without changing Stika's execution core:

```toml
[harnesses.codex-luna]
command = ["stika-harness-codex", "--model", "gpt-5.6-luna"]
model = "gpt-5.6-luna"
timeout = 900
network = true
guix = false
allowed_env = ["HOME", "CODEX_HOME"]
```

Only list environment variables the harness genuinely needs. Their names are versioned; their values are not.

## Evaluation privacy and tracking

Evaluation definitions under `.stika/evals/`, scorecards, hypothesis records, and the experiment log are versioned; they contain case IDs, aggregate/per-case scores, source and environment provenance, harness/model labels, and timestamps—but no raw prompts or outputs. Raw prompts, responses, traces, and artifacts stay in Git-local untracked state (`.git/stika/`). The default backend is `local`; set `[tracking] backend = "mlflow"` in `.stika/config.toml` (or `stika init --tracking mlflow`) with the `stika[mlflow]` extra installed to store them in a Git-local MLflow SQLite store, which `stika ui` requires.

Held-out eval cases, causal analysis, and agent-driven unattended loops are deliberately out of scope for v0.1 (see ADR-003).

## Reference example

`examples/ml-system-diagrams/` is a complete skill repository used to exercise these contracts end to end: an Agent Skill that turns a written description of an ML system into a D2 dataflow diagram, with fixtures, an expected semantic graph per case, artifact graders, and separate development and confirmation suites. Its graders extract the diagram's semantics from d2's own rendered output, so the evaluation can fail a diagram that renders perfectly but reverses an arrow or invents a connection. See [examples/ml-system-diagrams/README.md](examples/ml-system-diagrams/README.md).

## Development plan

The ordered implementation plan and boundaries are recorded in [PLAN.md](PLAN.md). Decisions: [ADR-001](ADR-001-v0.1-stack.md) stack, [ADR-002](ADR-002-v0.1-domain-boundaries.md) domain boundaries, [ADR-003](ADR-003-hypothesis-driven-model.md) hypothesis-driven model.
