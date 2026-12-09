from pathlib import Path

import pytest

from stika.cli import _print_primary
from stika.errors import ValidationError
from stika.experiments import (
    EXPERIMENT_HEADER,
    EXPERIMENT_LOG,
    ExperimentRow,
    HypothesisRecord,
    append_experiment,
    current_hypothesis,
    format_experiments,
    read_experiments,
    read_hypothesis,
    row_from_scorecard,
    write_hypothesis,
)
from stika.git import create_hypothesis_branch
from stika.promotion import evaluate_gates
from stika.util import source_digest

from test_git import git_repo


SCORECARD = {
    "schema_version": 3,
    "suite_id": "smoke",
    "suite_digest": "abc123",
    "primary_metric": {"name": "has-hello", "direction": "higher"},
    "metrics": {
        "baseline": {"has-hello": 0.5, "overall": 0.5, "cost": 0.0, "tokens": 0, "latency_seconds": 0.0, "crash_rate": 0.0},
        "candidate": {"has-hello": 1.0, "overall": 1.0, "cost": 0.0123, "tokens": 42, "latency_seconds": 1.5, "crash_rate": 0.0, "invalid_rate": 0.0},
        "delta": {"has-hello": 0.5},
    },
    "primary": {"baseline": 0.5, "candidate": 1.0, "delta": 0.5, "improved": True},
    "provenance": {
        "hypothesis": "greeting",
        "branch": "stika/demo/greeting",
        "statement": "Say\thello\nalways",
        "baseline_commit": "aaaaaaa",
        "candidate_commit": "worktree",
        "harness": "fixture",
        "model": "m",
        "timestamp": "2026-08-16T00:00:00Z",
    },
}


def test_hypothesis_record_roundtrip_and_current(tmp_path: Path) -> None:
    git_repo(tmp_path)
    with pytest.raises(ValidationError, match="Not on a hypothesis branch"):
        current_hypothesis(tmp_path)
    branch = create_hypothesis_branch(tmp_path, skill="demo", hypothesis="greeting")
    with pytest.raises(ValidationError, match="No hypothesis record"):
        current_hypothesis(tmp_path)
    rec = HypothesisRecord("greeting", 'Say "hello" more', branch, "main", "abc", "2026-01-01T00:00:00Z")
    path = write_hypothesis(tmp_path, rec)
    assert path == tmp_path / ".stika" / "hypotheses" / "greeting.toml"
    assert read_hypothesis(tmp_path, "greeting") == rec
    assert current_hypothesis(tmp_path) == rec


def test_write_hypothesis_rejects_multiline_statement(tmp_path: Path) -> None:
    rec = HypothesisRecord("x", "one\ntwo", "stika/demo/x", "main", "abc")
    with pytest.raises(ValidationError, match="single line"):
        write_hypothesis(tmp_path, rec)


@pytest.mark.parametrize("saved_delta", [None, 0.5], ids=["unavailable", "legacy-numeric"])
def test_consumers_withhold_incomplete_score_deltas(saved_delta, capsys):
    card = {
        **SCORECARD,
        "validity": {
            "complete": False,
            "candidate": {"case_repetitions": 2, "invalid": 1, "invalid_cases": ["hard"]},
        },
        "primary": {**SCORECARD["primary"], "candidate": None, "delta": saved_delta},
        "metrics": {**SCORECARD["metrics"], "delta": {"has-hello": saved_delta, "invalid_rate": 0.5}},
    }
    _print_primary(card)
    captured = capsys.readouterr()
    assert "baseline 0.5, candidate unavailable, delta unavailable" in captured.out
    assert "this comparison is incomplete" in captured.err
    row = row_from_scorecard(card, "inconclusive", "scorecard.json")
    assert row.delta == "" and row.candidate == ""
    quality, failures = evaluate_gates(card, [
        {"metric": "has-hello", "side": "delta", "minimum": 0},
        {"metric": "invalid_rate", "side": "delta", "minimum": 0},
    ])
    assert not quality.passed and quality.actual is None
    assert failures.passed and failures.actual == 0.5


def test_experiment_log_append_read_format(tmp_path: Path) -> None:
    row = row_from_scorecard(SCORECARD, "kept", ".stika/scorecards/smoke/greeting-worktree.json")
    assert row.statement == "Say hello always"
    assert row.cost == "0.0123" and row.tokens == "42" and row.delta == "0.5"
    assert row.invalid_rate == "0"
    append_experiment(tmp_path, row)
    append_experiment(tmp_path, row_from_scorecard(SCORECARD, "discarded", "x.json"))
    text = (tmp_path / EXPERIMENT_LOG).read_text(encoding="utf-8")
    lines = text.splitlines()
    assert lines[0] == EXPERIMENT_HEADER
    assert lines[0] == (
        "timestamp\thypothesis\tbranch\tsuite\tprimary_metric\tdirection\tbaseline\tcandidate\tdelta\tcost\ttokens"
        "\tlatency_seconds\tcrash_rate\tinvalid_rate\tresult\tbaseline_commit\tcandidate_commit\tsuite_digest\tharness\tmodel"
        "\tscorecard\tstatement"
    )
    assert len(lines) == 3
    rows = read_experiments(tmp_path)
    assert rows[0] == row
    assert rows[1].result == "discarded"
    table = format_experiments(rows)
    assert "greeting" in table and "kept" in table and "discarded" in table
    assert len({len(l) for l in table.splitlines()}) >= 1
    with pytest.raises(ValidationError, match="result"):
        append_experiment(tmp_path, ExperimentRow(**{**row.as_dict(), "result": "meh"}))


def test_read_experiments_empty(tmp_path: Path) -> None:
    assert read_experiments(tmp_path) == []
    assert format_experiments([]).startswith("timestamp")


def test_source_digest_ignores_scorecards_and_log(tmp_path: Path) -> None:
    git_repo(tmp_path)
    before = source_digest(tmp_path)
    (tmp_path / ".stika" / "scorecards").mkdir(parents=True)
    (tmp_path / ".stika" / "scorecards" / "x.json").write_text("{}", encoding="utf-8")
    (tmp_path / EXPERIMENT_LOG).write_text("hdr\n", encoding="utf-8")
    assert source_digest(tmp_path) == before
    (tmp_path / "SKILL.md").write_text("changed", encoding="utf-8")
    assert source_digest(tmp_path) != before
