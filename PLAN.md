# Stika — Sprints to v0.1

## Release objective

**Stika is the framework for systematic engineering and evaluation of agent skills.**

v0.1 must let a skill author define success, establish a baseline, test a
hypothesis, inspect outcomes, and preserve what they learned. A successful
release demonstrates that cycle through three generic example skills:

1. Technical diagramming, initially limited to dataflow diagrams.
2. Structured literature review.
3. Presentation generation, adapted from the user's existing work.

The engineering loop remains:

```text
task & metric -> eval set -> baseline
hypothesis -> experiment -> evidence -> kept / discarded / inconclusive
                                      -> learning recorded -> next hypothesis
```

The release is ready when an external author can complete this cycle without
maintainer assistance and use the findings to conduct a second experiment.
A positive score delta is not required; useful negative results count.

## Starting point and planning rules

The previous plan's implementation issues 1–16 are recorded as implemented.
They established the Python CLI, standard skill inspection, channels, Git
hypotheses, Guix execution, harness protocol, graders, scorecards, conclusions,
and local/optional MLflow tracking. These are the starting point, not evidence
that the release gates below are met. See `VALIDATION.md` for the historical
validation, which used an offline skill-text snapshot rather than behavioral
agent evaluation.

All checkboxes below describe remaining work. Sprints are ordered delivery
increments, not calendar commitments. Keep each sprint demonstrable and use
its exit criteria before proceeding to dependent work. Commands and schema
fields proposed here are design targets until implemented and documented.

Keep domain-specific task definitions, fixtures, graders, and rubrics in the
example skills. Stika owns the execution and evidence contracts. Avoid a
plugin framework or a separate core implementation for each example.

## Sprint 1 — Trustworthy experiments and records

**Outcome:** a scorecard accurately describes what ran, what was measured, and
which candidate the decision concerns.

- [ ] Resolve the experiment's harness, model, grader/judge configuration, and
  executable environment once and apply them consistently to both revisions.
  Reject accidental differences; record intentional environment changes as
  part of the experimental treatment rather than claiming identical conditions.
- [ ] Record effective configuration and source/environment digests for both
  sides. Record adapter/runtime versions where available; identify unmanaged
  environments explicitly. Do not describe a hosted model label as a fully
  reproducible model pin.
- [x] Validate suites, grader kinds/parameters, metric coverage, executable
  availability, and required judge configuration before executing cases.
  (`evaluation.validate_suite`, run before any agent is invoked.)
- [x] Separate task outcomes, execution failures, grading failures, and setup
  failures. Define which failures count against task success and which make
  the experiment incomplete/invalid. Missing executables or broken graders
  must not silently become evidence of poor skill quality.
  (`CaseResult.status` is `ok` / `run_failed` / `grader_failed`; a crash scores
  zero and counts in `crash_rate`, a measurement failure is excluded from every
  denominator and counts in `invalid_rate`.)
- [ ] Represent missing usage as unknown, including partial measurement
  coverage. Distinguish agent usage from judge usage and total experiment usage.
- [ ] Give LLM judges the task, rubric, and relevant reference material; require
  an explicit structured score and scale. Reject malformed/non-finite values
  instead of extracting an arbitrary number or guessing its scale.
- [x] Specify aggregation denominators and case weighting. Prevent accidental
  weighting changes from extra graders or repetitions and conflicting metric IDs.
  (Repetitions are averaged before cases, so each case weighs the same;
  duplicate grader ids within a case are rejected at load.)
- [x] Assign immutable experiment IDs. Preserve repeated evaluations and link
  every case/repetition to its execution, artifacts, and grading evidence.
  (`.git/stika/runs/<experiment_id>/<side>/<case>/<repetition>/`, listed by
  `stika evidence`; the scorecard records only the relative run path.)
- [ ] Make conclusion recording safe on cancellation, retry, and Git failure:
  no premature/duplicate log rows and no unrelated staged files in commits.
- [ ] Verify candidate content as well as revision before concluding, including
  dirty changes after evaluation of a committed candidate. Preserve a durable
  identity for evaluated working-tree snapshots and their resulting commits.
- [ ] Add focused regression tests for these integrity guarantees.
  (Done for preflight validation, the failure taxonomy, weighting, workspace
  isolation and artifact retention; not yet for cancelled conclusions or
  pre-staged unrelated files.)

**Exit criteria:** deliberate configuration mismatch, missing harness, broken
grader, repeated evaluation, cancelled conclusion, pre-staged unrelated file,
and changed candidate all produce explicit, correct behavior. Prior evidence
remains addressable after subsequent experiments.

**Landed so far.** Preflight validation, the three-way failure taxonomy,
case-equal weighting, and per-case-repetition evidence. Scorecards are schema
v3 and carry a `validity` block; the experiment log carries `invalid_rate`.
Still open: representing partial usage coverage as unknown rather than zero,
requiring an explicit structured score and scale from LLM judges, and treating
an intentional environment change as a declared experimental treatment.

## Sprint 2 — Task workspaces and outcome grading

**Outcome:** Stika evaluates artifacts produced by an agent in a reproducible
starting state.

- [x] Extend cases with task fixtures and expected artifact declarations using
  the smallest common contract needed by all three examples.
  (`EvalCase.fixtures` and `EvalCase.artifacts`; both are validated as relative,
  contained paths.)
- [x] Separate read-only skill source from the writable task workspace. Snapshot
  candidate source and initialize a fresh workspace per side/case/repetition.
  (`workspace.WorkspaceProvider`; fixtures are read from the experiment root so
  both sides receive identical task inputs.)
- [x] Extend the harness request with explicit task-workspace and artifact
  locations. Ensure the real adapter can create task outputs without editing
  the skill or leaking state into the next case.
  (Protocol v2 adds `workspace` and `artifacts`; `stika-harness-claude` is a
  real adapter that writes into the workspace. Under Guix the workspace is the
  only read-write mount and the skill is exposed read-only.)
- [x] Let graders inspect structured output and files in the completed task
  workspace; define their working directory, inputs, timeout, and environment.
  (New `file` grader kind; command graders run with the workspace as their
  working directory, the output on stdin, `{workspace}`/`{root}`/`{case_id}`/
  `{repetition}` substitution, `STIKA_*` environment variables and a timeout.)
- [x] Preserve declared artifacts and relevant diagnostics before cleaning up
  temporary workspaces. Keep raw material local by default.
  (Artifacts are collected before grading, so what is kept is the agent's
  output; `stika evidence` reads it back.)
- [~] Support deterministic artifact checks plus a human rubric. LLM judgments
  remain supplementary until checked against human-rated examples.
  (Deterministic artifact checks and the human grader exist; the calibration of
  a judge against human-rated examples does not.)
- [~] Add an actual no-skill execution mode with identical task inputs and tool
  access. Verify the target skill is absent from instructions and discovery;
  record adapter limitations rather than claiming an unsupported comparison.
  (`stika-harness-claude --no-skill` strips the skill from the prompt and
  documents that the CLI can still auto-discover skills; the faithful control
  needs `--claude-arg --disable-slash-commands`. Stika itself still has no
  first-class three-condition comparison.)
- [x] Verify fixture reset, artifact retention, grader access, and absence of
  cross-case state with integration tests.
  (`tests/test_workspace.py`.)

**Exit criteria:** an agent creates a file in a fresh task workspace, a grader
checks its contents, and the report can retrieve it after cleanup. The source
skill stays unchanged. No-skill and skill-assisted runs share the task setup.

## Sprint 3 — First experiment and useful reports

**Outcome:** a new author can reach and understand a real baseline without
inventing the setup workflow.

- [ ] Make initialization scaffold a task description, success criteria, and
  editable evaluation cases. Clearly distinguish fixture/demo execution from
  real skill evaluation.
- [ ] Provide a preflight command or equivalent setup check with actionable
  errors and a clear summary of what will run.
- [ ] Support baseline measurement before creating a hypothesis. Retain the
  hypothesis workflow for comparisons and decisions.
- [ ] Show planned case/repetition counts, baseline/candidate/judge calls,
  configured timeouts, and progress. Provide a run-count limit and interruption
  behavior that preserves completed evidence; show cost estimates only when
  a defensible estimate is available.
- [ ] Produce a terminal comparison report with per-case improvements,
  regressions, unchanged outcomes, invalid cases, metric coverage, sample
  counts, and variation across repetitions.
- [ ] Distinguish observed score changes from evidence of general improvement.
  Report distinct cases separately from repeated samples; do not treat repeats
  as new independent tasks. Record execution order and alternate sides to reduce
  systematic baseline-first timing effects.
- [ ] Provide local navigation from a case result to outputs, artifacts, and
  grading evidence without requiring MLflow.
- [ ] Export a concise Markdown report suitable for a README or pull request:
  hypothesis, configuration, outcome, regressions, limitations, reproduction.
  Raw prompts/outputs are excluded unless explicitly selected for export.
- [ ] Add a conclusion/learning note to each decision, including inconclusive
  and discarded experiments. Make the history of those decisions discoverable
  across hypothesis branches without merging discarded skill changes.
- [ ] Document a lightweight development-suite/confirmation-suite workflow.
  Keep confirmation cases out of skill authoring context and report any reuse.
  Automated holdout management and statistical significance testing are deferred.
- [ ] Test the published quick start from a fresh installed environment,
  including suite creation and the initial Git commit.

**Exit criteria:** the documented path produces a baseline, comparison, readable
report, and recorded learning. Invalid experiments cannot look like successful
quality evaluations. Users can inspect the evidence behind a regression.

## Sprint 4 — Dataflow diagramming reference skill

**Outcome:** the first complete behavioral engineering study and a reusable
artifact-evaluation example.

- [x] Define the initial scope as static dataflow diagrams from supplied system
  descriptions: entities/processes/stores, directed flows, and meaningful labels.
  Defer general UML, arbitrary technical illustration, and interactive diagrams.
  (`examples/ml-system-diagrams/SKILL.md`, narrowed to ML and data systems.)
- [x] Choose one text-based diagram source format and one renderer. Produce
  editable source plus a rendered preview; use the same tools in all conditions.
  (D2 source plus a rendered SVG; the reasoning and the alternatives are in
  `references/tooling-comparison.md`.)
- [x] Build a small curated development suite and separate confirmation suite.
  Cover simple pipelines, branching/merging flows, external boundaries,
  ambiguous descriptions, and cases where inventing a connection is incorrect.
- [x] Store expected semantic graphs or constraints. Grade required and forbidden
  flows, direction, labels, parse/render success, and unsupported additions.
  Accept semantically equivalent diagrams rather than exact source matching.
  (The graders extract d2's own resolved graph from its rendered SVG and match
  node ids, aliases and labels tolerantly, so equivalent diagrams score alike.)
- [ ] Define task success from explicit semantic requirements, with a separate
  human rubric for readability, layout, and label legibility. Do not make pixel
  similarity or successful rendering the primary quality measure.
- [ ] Run no-skill, original-skill, and candidate-skill conditions. Test at least
  two stated hypotheses, such as graph extraction before rendering or a final
  direction/label audit. Retain all results without selecting only improvements.
- [ ] Publish fixtures, graders, commands, permitted sample artifacts, exported
  report, and lessons. Run the selected candidate on confirmation cases.

**Exit criteria:** Stika detects a meaningful semantic defect even when the
image renders, and the study supports a keep/discard/inconclusive decision
with inspectable diagram artifacts.

## Sprint 5 — Structured literature review reference skill

**Outcome:** demonstrate engineering a workflow whose quality depends on
source-grounded claims, screening decisions, and structured synthesis.

- [ ] Define a review protocol: research question, inclusion/exclusion criteria,
  screening decisions, extraction fields, synthesis, and limitations.
- [ ] Use a fixed, redistribution-permitted source corpus for the core study.
  Include stable document IDs and provenance. Bound any document parsing needs
  with prepared source artifacts rather than building a document-ingestion platform.
- [ ] Include relevant and irrelevant studies, conflicting findings, duplicate
  records, and insufficient evidence. Create adjudicated expected screening and
  extraction results for a small development and confirmation set.
- [ ] Require a screening log, evidence/extraction table, and cited synthesis.
- [ ] Grade screening decisions, extraction accuracy, citation existence,
  claim-to-source support, contradictory evidence handling, and appropriate
  uncertainty. Citation existence alone is not evidence of claim support.
- [ ] Select a primary outcome metric before running; keep unsupported claims
  and omitted contradictory findings visible as guardrails. Calibrate any
  semantic judge with human-reviewed examples and retain its rationale locally.
- [ ] Compare no skill, original, and candidate on the same corpus. Test at least
  one hypothesis and evaluate the selected candidate on confirmation cases.
- [ ] Document that the fixed-corpus experiment measures screening/extraction/
  synthesis, not search completeness. Live search is a separately labeled,
  optional demonstration with recorded retrieval provenance.

**Exit criteria:** the evaluation can distinguish a fluent but unsupported
review from a source-grounded one, and the report makes that distinction visible.

## Sprint 6 — Presentation generation reference skill

**Outcome:** adapt the user's existing presentation work into the third example
and evaluate both content and the rendered artifact.

- [ ] Locate and review the user's existing presentation skill/workflow and
  representative outputs. Its location is currently unknown; obtaining it is
  a dependency for adaptation, not a reason to rebuild it from assumptions.
- [ ] Preserve its useful workflow, native output format, and design conventions.
  Document external assets, rendering dependencies, and reuse permissions.
- [ ] Define cases as a fixed source brief, audience, purpose, required facts,
  and length/time constraints. Use distinct development and confirmation briefs.
- [ ] Require editable presentation source plus a rendered preview/export using
  the existing workflow's format. Avoid adding several presentation backends.
- [ ] Grade factual fidelity, coverage, narrative structure, audience fit, and
  compliance with constraints. Check rendering, clipping/overflow, missing
  assets, and legibility where feasible; retain human visual review for qualities
  that automated checks cannot reliably judge.
- [ ] Define an anchored primary rubric and explicit factual/layout guardrails.
  Calibrate the rubric on existing outputs before comparing candidates.
- [ ] Run original versus candidate and a no-skill condition where supported.
  Test at least one hypothesis, for example outlining before layout or reviewing
  rendered slides before completion. Confirm on additional briefs.
- [ ] Publish a permitted before/after example with the evidence and limitations,
  including cases where visual polish and factual quality disagree.

**Exit criteria:** the inherited workflow runs through Stika, outputs remain
inspectable, and a decision is supported by both content and presentation checks.

## Sprint 7 — External trial and release preparation

**Outcome:** a usable, installable v0.1 with evidence supporting its promise.

- [ ] Have at least two external authors follow the instructions without live
  maintainer guidance. Record time to first useful finding and setup failures;
  observe whether they can complete a second experiment themselves.
- [ ] Fix blockers found in those trials before adding optional features.
- [ ] Run tests in a clean installation, including built-package installation,
  console-script availability, the full quick start, and all example smoke suites.
  Keep ordinary CI offline; execute real model studies as explicit release checks.
- [ ] Verify the supported Python/platform scope and optional-dependency behavior.
  Test managed and unmanaged environment reporting; document actual support.
- [ ] Update README, DATA-FLOW, VALIDATION, and ADRs to the implemented contracts.
  Resolve ADR-003's holdout deferral with the lightweight confirmation workflow
  and its blanket crash-as-zero treatment with explicit measurement failures.
- [ ] Correct privacy wording: versioned eval definitions may contain prompts;
  sanitized scorecards omit raw content. Document artifact retention and exports.
- [ ] Document v0.1 format compatibility, known limitations, failure recovery,
  and how to integrate kept changes or recover records from discarded branches.
- [ ] Package the three examples with fixtures, metrics, reproducible commands,
  and reports. Label offline smoke checks separately from behavioral evidence.
- [ ] Prepare release notes and the package/release artifacts. Publishing is a
  separate explicit action after the release checks pass.

**Exit criteria:** clean installation checks pass; all three examples have real
behavioral evidence; external users complete the loop; known limitations match
the documentation. No universal claims of skill quality or guaranteed improvement.

## Scope boundaries

- Keep standard Agent Skills compatibility and `.stika/` configuration.
- Keep Git, Guix support, the subprocess harness contract, and optional MLflow.
  Require Guix only for experiments configured to use it; make pins and unmanaged
  execution explicit. Do not add more environment or tracking backends for v0.1.
- Retain existing channels/install functionality; defer further distribution work.
- Focus on one explicitly selected skill per experiment. Defer activation testing,
  multi-skill interactions, broad model matrices, and dependent-skill locking.
- Defer autonomous hypothesis loops, automatic eval generation, hosted dashboards,
  leaderboards, certifications, registries, and generic orchestration frameworks.
- Use three examples to validate the same core contracts. Restrict each example's
  format and task scope before adding domain-specific framework machinery.

## Final release checklist

- [ ] Experiments compare declared conditions and preserve immutable evidence.
- [ ] Invalid measurements are distinguishable from poor task outcomes.
- [ ] Fresh task workspaces and artifact graders work with a real agent harness.
- [ ] Baseline setup, hypothesis testing, reporting, and learning form one usable loop.
- [ ] Dataflow diagrams, structured reviews, and presentations each demonstrate it.
- [ ] Confirmation runs and unsuccessful experiments are represented honestly.
- [ ] New users can install Stika and conduct two experiments without assistance.
