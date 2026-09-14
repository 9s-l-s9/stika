from pathlib import Path

import pytest

from stika.errors import ValidationError
from stika.promotion import check_promotion, evaluate_gates, promote, verify_scorecard_freshness
from stika.util import run_command

from test_git import git_repo


def test_promotion_gate_passes_and_fails():
    card = {"metrics": {"candidate": {"overall": 0.8}, "delta": {"overall": -0.1}}}
    gates = [{"metric": "overall", "minimum": 0.75}]
    assert evaluate_gates(card, gates)[0].passed
    report = check_promotion(card, [{"metric": "overall", "minimum": 0.9}])
    assert not report.admissible


def test_failed_gate_can_be_explicitly_overridden():
    card = {"metrics": {"candidate": {"overall": 0.2}}}
    report = check_promotion(
        card,
        [{"metric": "overall", "minimum": 0.9}],
        override=True,
        override_reason="intentional exploratory hypothesis",
    )
    assert report.admissible
    assert report.overridden


def test_gate_can_target_non_regression_delta():
    card = {"metrics": {"candidate": {"overall": 0.8}, "delta": {"overall": 0.1}}}
    gate = {"metric": "overall", "side": "delta", "minimum": 0}
    assert evaluate_gates(card, [gate])[0].passed


def test_verify_scorecard_freshness():
    card = {"suite_digest": "s1", "provenance": {"candidate_commit": "worktree", "candidate_source_digest": "d1"}}
    verify_scorecard_freshness(card, suite="s1", candidate_source_digest="d1", candidate_commit="abc")
    with pytest.raises(ValidationError, match="suite digest"):
        verify_scorecard_freshness(card, suite="s2", candidate_source_digest="d1", candidate_commit="abc")
    with pytest.raises(ValidationError, match="source digest"):
        verify_scorecard_freshness(card, suite="s1", candidate_source_digest="d2", candidate_commit="abc")
    card = {"suite_digest": "s1", "provenance": {"candidate_commit": "abcdef0123", "candidate_source_digest": "d1"}}
    verify_scorecard_freshness(card, suite="s1", candidate_source_digest="d1", candidate_commit="abcdef0123")
    with pytest.raises(ValidationError, match="source digest"):
        verify_scorecard_freshness(card, suite="s1", candidate_source_digest="other", candidate_commit="abcdef0123")
    with pytest.raises(ValidationError, match="candidate commit"):
        verify_scorecard_freshness(card, suite="s1", candidate_source_digest="d1", candidate_commit="fffffff")


@pytest.mark.parametrize(
    ("provenance", "expected"),
    [
        ({"candidate_commit": "abcdef0123"}, "source digest provenance"),
        ({"candidate_source_digest": "d1"}, "candidate commit provenance"),
        ({}, "candidate provenance"),
    ],
)
def test_verify_scorecard_freshness_fails_closed_without_provenance(provenance, expected):
    card = {"suite_digest": "s1", "provenance": provenance}
    with pytest.raises(ValidationError, match=expected):
        verify_scorecard_freshness(card, suite="s1", candidate_source_digest="d1", candidate_commit="abc")


def test_promote_commits_only_explicit_paths_with_trailers(tmp_path: Path) -> None:
    git_repo(tmp_path)
    (tmp_path / "SKILL.md").write_text("---\nname: demo\ndescription: better\n---\n", encoding="utf-8")
    (tmp_path / "scratch.txt").write_text("not staged", encoding="utf-8")
    card = {
        "suite_id": "smoke",
        "suite_digest": "s1",
        "metrics": {"candidate": {"overall": 0.9}},
        "provenance": {
            "hypothesis": "greeting",
            "statement": "Say hello",
            "candidate_commit": "worktree",
            "environment_digest": "env1",
        },
    }
    assert promote(tmp_path, card, paths=["SKILL.md"], confirm=False)["committed"] is False
    outcome = promote(tmp_path, card, paths=["SKILL.md"], confirm=True)
    assert outcome["committed"]
    body = run_command(["git", "-C", str(tmp_path), "log", "-1", "--format=%B"]).stdout
    assert "Stika-Hypothesis: greeting" in body
    assert "Stika-Suite: smoke" in body
    assert "Stika-Scorecard: s1" in body
    assert "Stika-Candidate: worktree" in body
    assert "Stika-Environment: env1" in body
    assert "Stika-Result: kept" in body
    assert body.startswith("Keep hypothesis greeting")
    assert run_command(["git", "-C", str(tmp_path), "status", "--porcelain"]).stdout.strip() == "?? scratch.txt"
