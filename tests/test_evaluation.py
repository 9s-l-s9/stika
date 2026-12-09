import json
from pathlib import Path

import pytest

from stika.errors import ValidationError
from stika.evaluation import (
    aggregate_results,
    build_scorecard,
    run_experiment,
    evaluate_suite,
    grade_deterministic,
    grade_human,
    grade_llm,
    load_suite,
    primary_value,
    suite_digest,
)
from stika.harness import HarnessExecution
from stika.models import HarnessResult


def load_suite_from_text(tmp_path: Path, text: str, name: str = "suite.yaml"):
    suite_file = tmp_path / name
    suite_file.write_text(text, encoding="utf-8")
    return load_suite(suite_file)


def simple_suite(tmp_path: Path, **overrides):
    payload = {
        "id": "smoke",
        "primary_metric": "has-hello",
        "cases": [{"id": "greeting", "prompt": "Say hello", "repetitions": 2,
                   "graders": [{"id": "has-hello", "type": "contains", "value": "hello"}]}],
        "gates": [{"metric": "overall", "minimum": 1}],
    }
    payload.update(overrides)
    return load_suite_from_text(tmp_path, json.dumps(payload))


def test_load_and_run_suite(tmp_path: Path):
    suite = simple_suite(tmp_path)
    assert suite.primary_metric == "has-hello"
    assert suite.direction == "higher"
    results = evaluate_suite(suite, lambda case: "hello")
    assert len(results) == 2
    assert results[0].scores == {"has-hello": 1.0}
    card = build_scorecard(suite, results, results)
    assert card["schema_version"] == 4
    assert card["metrics"]["candidate"]["overall"] == 1.0
    assert card["primary_metric"] == {"name": "has-hello", "direction": "higher"}
    assert card["primary"] == {"baseline": 1.0, "candidate": 1.0, "delta": 0.0, "improved": None}
    assert card["provenance"] == {}
    assert "output" not in str(card)


def test_primary_metric_is_required(tmp_path: Path):
    with pytest.raises(ValidationError, match="primary_metric"):
        simple_suite(tmp_path, primary_metric=None)


def test_primary_metric_must_be_grader_id_or_overall(tmp_path: Path):
    with pytest.raises(ValidationError, match="primary_metric"):
        simple_suite(tmp_path, primary_metric="nope")
    suite = simple_suite(tmp_path, primary_metric="overall")
    assert suite.primary_metric == "overall"


def test_direction_is_validated(tmp_path: Path):
    with pytest.raises(ValidationError, match="direction"):
        simple_suite(tmp_path, direction="sideways")
    assert simple_suite(tmp_path, direction="lower").direction == "lower"


def test_suite_digest_includes_primary_metric_and_direction(tmp_path: Path):
    a = simple_suite(tmp_path, name="a.yaml")
    b = simple_suite(tmp_path, primary_metric="overall")
    c = simple_suite(tmp_path, direction="lower")
    assert suite_digest(a) == suite_digest(simple_suite(tmp_path))
    assert len({suite_digest(a), suite_digest(b), suite_digest(c)}) == 3


def test_deterministic_graders():
    assert grade_deterministic("alpha beta", {"type": "contains", "value": "beta"}) == 1
    assert grade_deterministic("alpha", {"type": "not_contains", "value": "beta"}) == 1
    assert grade_deterministic("abc-42", {"type": "regex", "value": r"\d+"}) == 1


def test_human_and_llm_graders_can_be_configured_without_interaction():
    assert grade_human("output", {"type": "human", "score": 0.75}) == 0.75
    assert grade_llm("output", {"type": "llm_judge", "rubric": "quality"}, judge=lambda request: {"score": 0.8}) == 0.8


def test_crashed_case_is_scored_zero_and_counted(tmp_path: Path):
    suite = load_suite_from_text(tmp_path, json.dumps({
        "id": "x", "primary_metric": "good",
        "cases": [
            {"id": "ok", "prompt": "p", "graders": [{"id": "good", "type": "contains", "value": "good"},
                                                     {"id": "long", "type": "regex", "value": ".{4,}"}]},
            {"id": "boom", "prompt": "p", "graders": [{"id": "good", "type": "contains", "value": "good"}]},
        ],
    }))

    def runner(case):
        if case.id == "boom":
            raise RuntimeError("kaboom")
        return "good"

    results = evaluate_suite(suite, runner)
    crashed = [r for r in results if r.case_id == "boom"][0]
    assert crashed.error == "kaboom"
    assert crashed.scores == {"good": 0.0}
    assert crashed.status == "run_failed"
    metrics = aggregate_results(results)
    assert metrics["good"] == 0.5  # 1.0 and 0.0, crashed counted not dropped
    assert metrics["long"] == 1.0
    # Cases carry equal weight: "ok" scores 1.0 over its two graders, "boom" 0.0.
    assert metrics["overall"] == 0.5
    assert metrics["crash_rate"] == 0.5
    assert metrics["invalid_rate"] == 0.0
    card = build_scorecard(suite, results, results)
    statuses = {c["case_id"]: c["status"] for c in card["cases"]["candidate"]}
    assert statuses == {"ok": "passed", "boom": "crashed"}
    assert card["cases"]["candidate"][0]["scores"] == {"good": 0.0}


def test_missing_judge_is_refused_before_running(tmp_path: Path):
    suite = load_suite_from_text(tmp_path, json.dumps({
        "id": "x", "primary_metric": "llm",
        "cases": [{"id": "c", "prompt": "p", "graders": [{"id": "llm", "type": "llm_judge"}]}],
    }))

    def forbidden(case):
        raise AssertionError("no agent should run when the suite cannot be graded")

    with pytest.raises(ValidationError, match="no judge harness is configured"):
        evaluate_suite(suite, forbidden)


def test_grader_failure_is_invalid_not_a_zero(tmp_path: Path):
    suite = load_suite_from_text(tmp_path, json.dumps({
        "id": "x", "primary_metric": "llm",
        "cases": [
            {"id": "measured", "prompt": "p", "graders": [{"id": "llm", "type": "llm_judge"}]},
            {"id": "broken", "prompt": "p", "graders": [{"id": "llm", "type": "llm_judge"}]},
        ],
    }))

    def judge(request):
        return "not a number at all" if request["case_id"] == "broken" else 1.0

    results = evaluate_suite(suite, lambda c: "out", judge=judge)
    broken = [r for r in results if r.case_id == "broken"][0]
    assert broken.status == "grader_failed" and broken.error and not broken.measured
    metrics = aggregate_results(results)
    # The unmeasured case is excluded from the score rather than counted as 0.
    assert metrics["llm"] == 1.0
    assert metrics["overall"] == 1.0
    assert metrics["crash_rate"] == 0.0
    assert metrics["invalid_rate"] == 0.5
    card = build_scorecard(suite, results, results)
    assert card["validity"]["complete"] is False
    assert card["validity"]["candidate"] == {
        "case_repetitions": 2, "measured": 1, "invalid": 1, "run_failed": 0, "invalid_cases": ["broken"],
    }
    statuses = {c["case_id"]: c["status"] for c in card["cases"]["candidate"]}
    assert statuses == {"measured": "passed", "broken": "invalid"}
    assert card["primary"] == {"baseline": 1.0, "candidate": 1.0, "delta": None, "improved": None}
    assert card["metrics"]["delta"]["llm"] is None
    assert card["metrics"]["delta"]["overall"] is None
    assert card["cases"]["candidate"][0]["scores"] == {}


@pytest.mark.parametrize("easy_grader, candidate_primary", [("quality", 1.0), ("other", None)])
def test_missing_candidate_measurement_cannot_imply_improvement(tmp_path, easy_grader, candidate_primary):
    suite = simple_suite(tmp_path, primary_metric="quality", cases=[
        {"id": "easy", "prompt": "p", "graders": [{"id": easy_grader, "type": "llm_judge"}]},
        {"id": "hard", "prompt": "p", "graders": [{"id": "quality", "type": "llm_judge"}]},
    ])
    card = run_experiment(
        suite,
        lambda case: "1" if case.id == "easy" else "0",
        lambda case: "1" if case.id == "easy" else "unreadable",
        judge=lambda request: request["output"],
    )
    assert card["primary"] == {
        "baseline": 0.5 if easy_grader == "quality" else 0.0,
        "candidate": candidate_primary, "delta": None, "improved": None,
    }
    assert card["validity"]["complete"] is False
    assert card["validity"]["candidate"]["invalid_cases"] == ["hard"]
    deltas = card["metrics"]["delta"]
    assert deltas["quality"] is None and deltas["overall"] is None
    assert deltas["invalid_rate"] == 0.5
    assert [r["scores"] for r in card["cases"]["baseline"]] == [{easy_grader: 1.0}, {"quality": 0.0}]
    assert [r["scores"] for r in card["cases"]["candidate"]] == [{easy_grader: 1.0}, {}]


def test_scorecard_requires_each_planned_repetition(tmp_path):
    suite = simple_suite(tmp_path)
    results = evaluate_suite(suite, lambda c: "hello")
    for candidate in (results[:1], [results[0], results[0]]):
        with pytest.raises(ValidationError, match="one candidate result"):
            build_scorecard(suite, results, candidate)
    with pytest.raises(ValidationError, match="one baseline result"):
        build_scorecard(suite, results[:1], results[:1])


def test_repetitions_and_extra_graders_do_not_reweight_cases(tmp_path: Path):
    suite = load_suite_from_text(tmp_path, json.dumps({
        "id": "x", "primary_metric": "overall",
        "cases": [
            {"id": "heavy", "prompt": "p", "repetitions": 4,
             "graders": [{"id": "a", "type": "contains", "value": "yes"},
                         {"id": "b", "type": "contains", "value": "yes"},
                         {"id": "c", "type": "contains", "value": "yes"}]},
            {"id": "light", "prompt": "p", "graders": [{"id": "a", "type": "contains", "value": "yes"}]},
        ],
    }))
    results = evaluate_suite(suite, lambda case: "yes" if case.id == "heavy" else "no")
    # Four repetitions and three graders must not outvote the single failing case.
    assert aggregate_results(results)["overall"] == 0.5
    assert aggregate_results(results)["a"] == 0.5


def test_secondary_metrics_from_harness_execution(tmp_path: Path):
    suite = load_suite_from_text(tmp_path, json.dumps({
        "id": "x", "primary_metric": "overall",
        "cases": [{"id": "a", "prompt": "p", "repetitions": 2, "graders": [{"type": "contains", "value": "ok"}]},
                  {"id": "b", "prompt": "p", "graders": [{"type": "contains", "value": "ok"}]}],
    }))
    calls = iter([
        HarnessExecution(HarnessResult("ok", usage={"cost": 0.5, "tokens": 100}), ("h",), duration_seconds=1.0),
        HarnessExecution(HarnessResult("ok", usage={"cost": 0.25, "input_tokens": 30, "output_tokens": 20}), ("h",), duration_seconds=3.0),
        HarnessResult("ok", usage={"cost": 1.0}),  # no latency known
    ])
    results = evaluate_suite(suite, lambda case, rep: next(calls))
    assert results[0].usage == {"cost": 0.5, "tokens": 100.0}
    assert results[0].latency_seconds == 1.0
    assert results[2].latency_seconds is None
    metrics = aggregate_results(results)
    assert metrics["cost"] == 1.75
    assert metrics["tokens"] == 150.0
    assert metrics["latency_seconds"] == 2.0
    assert metrics["crash_rate"] == 0.0
    assert metrics["overall"] == 1.0
    assert primary_value(metrics, suite) == 1.0


def test_secondary_metrics_defaults_and_string_runner():
    metrics = aggregate_results([])
    assert metrics == {
        "overall": 0.0, "cost": 0.0, "tokens": 0.0, "latency_seconds": 0.0, "crash_rate": 0.0, "invalid_rate": 0.0,
    }


def test_primary_value_missing_metric(tmp_path: Path):
    suite = simple_suite(tmp_path)
    with pytest.raises(ValidationError, match="has-hello"):
        primary_value({"overall": 1.0}, suite)


def test_run_experiment_higher_direction(tmp_path: Path):
    suite = load_suite_from_text(tmp_path, json.dumps({"id": "x", "primary_metric": "g", "cases": [{"id": "c", "prompt": "p",
        "graders": [{"id": "g", "type": "contains", "value": "good"}]}]}))
    card = run_experiment(suite, lambda c: "bad", lambda c: "good")
    assert card["metrics"]["candidate"]["overall"] > card["metrics"]["baseline"]["overall"]
    assert card["primary"] == {"baseline": 0.0, "candidate": 1.0, "delta": 1.0, "improved": True}
    worse = run_experiment(suite, lambda c: "good", lambda c: "bad")
    assert worse["primary"]["improved"] is False


def test_direction_lower_flips_improved(tmp_path: Path):
    suite = load_suite_from_text(tmp_path, json.dumps({"id": "x", "primary_metric": "g", "direction": "lower",
        "cases": [{"id": "c", "prompt": "p", "graders": [{"id": "g", "type": "contains", "value": "good"}]}]}))
    card = run_experiment(suite, lambda c: "good", lambda c: "bad")
    assert card["primary_metric"] == {"name": "g", "direction": "lower"}
    assert card["primary"]["delta"] == -1.0
    assert card["primary"]["improved"] is True
    worse = run_experiment(suite, lambda c: "bad", lambda c: "good")
    assert worse["primary"]["improved"] is False
    same = run_experiment(suite, lambda c: "good", lambda c: "good")
    assert same["primary"]["improved"] is None


def test_scorecard_provenance_is_single_mapping_dropping_none(tmp_path: Path):
    suite = simple_suite(tmp_path)
    results = evaluate_suite(suite, lambda c: "hello")
    card = build_scorecard(suite, results, results, provenance={
        "hypothesis": "shorter-prompt", "branch": "stika/skill/shorter-prompt", "statement": "Expect X",
        "baseline_ref": "main", "candidate_ref": None, "candidate_commit": "worktree", "harness": "fixture",
    })
    assert card["provenance"] == {
        "hypothesis": "shorter-prompt", "branch": "stika/skill/shorter-prompt", "statement": "Expect X",
        "baseline_ref": "main", "candidate_commit": "worktree", "harness": "fixture",
    }
    card2 = run_experiment(suite, lambda c: "hello", lambda c: "hello", provenance={"model": "m"})
    assert card2["provenance"] == {"model": "m"}
    assert set(card2) == {"schema_version", "suite_id", "suite_digest", "primary_metric", "metrics", "primary",
                          "validity", "cases", "gates", "provenance"}


def test_scorecard_does_not_expose_failure_details(tmp_path: Path):
    suite = load_suite_from_text(tmp_path, json.dumps({"id": "x", "primary_metric": "overall",
        "cases": [{"id": "c", "prompt": "secret prompt", "graders": []}]}))
    card = run_experiment(suite, lambda c: (_ for _ in ()).throw(RuntimeError("secret output")), lambda c: "ok")
    serialized = json.dumps(card)
    assert "secret prompt" not in serialized
    assert "secret output" not in serialized
    assert '"status": "crashed"' in serialized


def command_suite(tmp_path: Path):
    return load_suite_from_text(tmp_path, json.dumps({
        "id": "cmd", "primary_metric": "grep",
        "cases": [{"id": "c", "prompt": "p",
                   "graders": [{"id": "grep", "type": "command", "command": ["grep", "-q", "hello"]}]}],
    }))


def test_unknown_grader_type_is_refused_at_load(tmp_path: Path):
    with pytest.raises(ValidationError, match="not a supported grader kind"):
        load_suite_from_text(tmp_path, json.dumps({
            "id": "x", "primary_metric": "overall",
            "cases": [{"id": "c", "prompt": "p", "graders": [{"id": "g", "type": "vibes"}]}],
        }))


def test_duplicate_grader_ids_in_a_case_are_refused(tmp_path: Path):
    with pytest.raises(ValidationError, match="duplicate grader ids"):
        load_suite_from_text(tmp_path, json.dumps({
            "id": "x", "primary_metric": "g",
            "cases": [{"id": "c", "prompt": "p", "graders": [
                {"id": "g", "type": "contains", "value": "a"},
                {"id": "g", "type": "contains", "value": "b"}]}],
        }))


def test_missing_grader_executable_is_refused_before_running(tmp_path: Path):
    suite = load_suite_from_text(tmp_path, json.dumps({
        "id": "x", "primary_metric": "overall",
        "cases": [{"id": "c", "prompt": "p", "graders": [
            {"id": "g", "type": "command", "command": ["stika-definitely-not-installed"]}]}],
    }))

    def forbidden(case):
        raise AssertionError("no agent should run when a grader cannot execute")

    with pytest.raises(ValidationError, match="not installed"):
        evaluate_suite(suite, forbidden, allow_command_graders=True)


def test_command_grader_refused_without_opt_in(tmp_path: Path):
    suite = command_suite(tmp_path)
    with pytest.raises(ValidationError, match="--allow-command-graders"):
        evaluate_suite(suite, lambda c: "hello")
    with pytest.raises(ValidationError, match="--allow-command-graders"):
        run_experiment(suite, lambda c: "hello", lambda c: "hello")


def test_command_grader_runs_with_opt_in(tmp_path: Path):
    suite = command_suite(tmp_path)
    results = evaluate_suite(suite, lambda c: "hello", allow_command_graders=True)
    assert results[0].error is None
    assert results[0].scores == {"grep": 1.0}
    card = run_experiment(suite, lambda c: "nope", lambda c: "hello", allow_command_graders=True)
    assert card["primary"]["improved"] is True


def test_no_alias_names_exported():
    import stika.evaluation as ev

    for name in ("load_evaluation_suite", "run_evaluation", "make_scorecard"):
        assert not hasattr(ev, name)
