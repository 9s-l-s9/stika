import json
import subprocess
from pathlib import Path

from stika.cli import main


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, text=True, capture_output=True).stdout.strip()


def test_hypothesis_evaluate_conclude_workflow(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "demo-skill"
    repo.mkdir()
    (repo / "SKILL.md").write_text("---\nname: demo-skill\ndescription: Test workflow.\n---\n\nInstructions.\n")
    git(repo, "init")
    git(repo, "config", "user.name", "Stika Tests")
    git(repo, "config", "user.email", "stika@example.invalid")
    assert main(["init", str(repo)]) == 0
    suite = {
        "id": "smoke",
        "primary_metric": "echo",
        "cases": [{"id": "one", "prompt": "hello", "graders": [{"id": "echo", "type": "equals", "value": "hello"}]}],
        "gates": [{"metric": "overall", "minimum": 1}],
    }
    (repo / ".stika" / "evals" / "smoke.json").write_text(json.dumps(suite))
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Initial skill")
    baseline = git(repo, "rev-parse", "HEAD")
    assert main(["hypothesis", "echo-hypothesis", "--expect", "echoing improves echo", "--path", str(repo)]) == 0
    assert git(repo, "branch", "--show-current") == "stika/demo-skill/echo-hypothesis"
    record = (repo / ".stika" / "hypotheses" / "echo-hypothesis.toml").read_text()
    assert "echoing improves echo" in record and baseline in record
    (repo / "SKILL.md").write_text("---\nname: demo-skill\ndescription: Test workflow.\n---\n\nBetter instructions.\n")
    assert main(["evaluate", "--path", str(repo), "--suite", "smoke"]) == 0
    scorecard_path = next((repo / ".stika" / "scorecards" / "smoke").glob("echo-hypothesis-worktree-*.json"))
    scorecard = json.loads(scorecard_path.read_text())
    assert scorecard["schema_version"] == 3
    assert scorecard["primary"]["candidate"] == 1
    assert scorecard["provenance"]["baseline_commit"] == baseline
    assert scorecard["provenance"]["statement"] == "echoing improves echo"
    assert "hello" not in json.dumps(scorecard)
    assert main(["conclude", "kept", "--path", str(repo), "--suite", "smoke", "--yes"]) == 0
    body = git(repo, "show", "-s", "--format=%B", "HEAD")
    assert "Stika-Suite: smoke" in body and "Stika-Result: kept" in body and "Stika-Hypothesis: echo-hypothesis" in body
    committed = git(repo, "show", "--name-only", "--format=", "HEAD").splitlines()
    assert "SKILL.md" in committed and ".stika/experiments.tsv" in committed
    assert not git(repo, "status", "--porcelain")
    log = (repo / ".stika" / "experiments.tsv").read_text().splitlines()
    assert log[0].startswith("timestamp\thypothesis")
    assert "\tkept\t" in log[1]
    assert main(["log", "--path", str(repo)]) == 0
    assert "echo-hypothesis" in capsys.readouterr().out


def test_discarded_result_is_recorded_without_promoting(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "demo-skill"
    repo.mkdir()
    (repo / "SKILL.md").write_text("---\nname: demo-skill\ndescription: Test workflow.\n---\n\nInstructions.\n")
    git(repo, "init")
    git(repo, "config", "user.name", "Stika Tests")
    git(repo, "config", "user.email", "stika@example.invalid")
    assert main(["init", str(repo)]) == 0
    suite = {"id": "smoke", "primary_metric": "echo", "cases": [{"id": "one", "prompt": "hello", "graders": [{"id": "echo", "type": "equals", "value": "nope"}]}]}
    (repo / ".stika" / "evals" / "smoke.json").write_text(json.dumps(suite))
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Initial skill")
    assert main(["hypothesis", "worse", "--expect", "this will not help", "--path", str(repo)]) == 0
    (repo / "SKILL.md").write_text("---\nname: demo-skill\ndescription: Test workflow.\n---\n\nWorse.\n")
    assert main(["evaluate", "--path", str(repo), "--suite", "smoke"]) == 0
    assert main(["conclude", "discarded", "--path", str(repo), "--suite", "smoke"]) == 0
    committed = git(repo, "show", "--name-only", "--format=", "HEAD").splitlines()
    assert "SKILL.md" not in committed and ".stika/experiments.tsv" in committed
    assert "Stika-Result: discarded" in git(repo, "show", "-s", "--format=%B", "HEAD")
    assert git(repo, "status", "--porcelain").strip() == "M SKILL.md"


def test_conclude_rejects_stale_scorecard(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "demo-skill"
    repo.mkdir()
    (repo / "SKILL.md").write_text("---\nname: demo-skill\ndescription: Test workflow.\n---\n\nInstructions.\n")
    git(repo, "init")
    git(repo, "config", "user.name", "Stika Tests")
    git(repo, "config", "user.email", "stika@example.invalid")
    assert main(["init", str(repo)]) == 0
    suite = {"id": "smoke", "primary_metric": "echo", "cases": [{"id": "one", "prompt": "hello", "graders": [{"id": "echo", "type": "equals", "value": "hello"}]}]}
    (repo / ".stika" / "evals" / "smoke.json").write_text(json.dumps(suite))
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Initial skill")
    assert main(["hypothesis", "h1", "--expect", "x", "--path", str(repo)]) == 0
    assert main(["evaluate", "--path", str(repo), "--suite", "smoke"]) == 0
    (repo / "SKILL.md").write_text("---\nname: demo-skill\ndescription: Test workflow.\n---\n\nChanged after evaluation.\n")
    assert main(["conclude", "kept", "--path", str(repo), "--suite", "smoke", "--yes"]) == 2
    assert "re-run `stika evaluate`" in capsys.readouterr().err


def test_evaluation_preserves_nested_skill_path(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "collection"
    skill = repo / "skills" / "nested-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: nested-skill\ndescription: Nested skill.\n---\n")
    git(repo, "init")
    git(repo, "config", "user.name", "Stika Tests")
    git(repo, "config", "user.email", "stika@example.invalid")
    assert main(["init", str(skill)]) == 0
    suite = {"id": "nested", "primary_metric": "overall", "cases": [{"id": "one", "prompt": "ok", "graders": [{"type": "equals", "value": "ok"}]}]}
    (skill / ".stika" / "evals" / "nested.json").write_text(json.dumps(suite))
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Nested skill")
    assert main(["hypothesis", "nested-h", "--expect", "nesting works", "--path", str(skill)]) == 0
    assert main(["evaluate", "--path", str(skill), "--suite", "nested"]) == 0
    assert list((skill / ".stika" / "scorecards" / "nested").glob("nested-h-worktree-*.json"))


def prepared_experiment(tmp_path: Path) -> Path:
    repo = tmp_path / "skill"
    repo.mkdir()
    (repo / "SKILL.md").write_text("---\nname: demo\ndescription: Demo.\n---\nInstructions.\n")
    git(repo, "init")
    git(repo, "config", "user.name", "Stika Tests")
    git(repo, "config", "user.email", "stika@example.invalid")
    assert main(["init", str(repo)]) == 0
    suite = {"id": "smoke", "primary_metric": "overall", "cases": [{"id": "one", "prompt": "hello", "graders": [{"type": "equals", "value": "hello"}]}]}
    (repo / ".stika/evals/smoke.json").write_text(json.dumps(suite))
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Baseline")
    assert main(["hypothesis", "trial", "--expect", "test change", "--path", str(repo)]) == 0
    return repo


def test_repeated_evaluations_preserve_evidence(tmp_path: Path):
    repo = prepared_experiment(tmp_path)
    args = ["evaluate", "--path", str(repo), "--suite", "smoke"]
    assert main(args) == 0
    first = next((repo / ".stika/scorecards/smoke").glob("*.json"))
    original = first.read_bytes()
    assert main(args) == 0
    paths = list(first.parent.glob("*.json"))
    assert len(paths) == 2
    assert first.read_bytes() == original
    cards = [json.loads(path.read_text()) for path in paths]
    assert len({card["provenance"]["experiment_id"] for card in cards}) == 2
    assert all(card["provenance"]["environment_digest"] == "unmanaged" for card in cards)


def test_configuration_mismatch_fails_before_running(tmp_path: Path, monkeypatch, capsys):
    repo = prepared_experiment(tmp_path)
    config = repo / ".stika/config.toml"
    config.write_text(config.read_text().replace('model = "fixture"', 'model = "different"'))
    def forbidden(*args, **kwargs):
        raise AssertionError("No harness should run")
    monkeypatch.setattr("stika.cli._execute", forbidden)
    assert main(["evaluate", "--path", str(repo), "--suite", "smoke"]) == 2
    assert "baseline harness configuration differs" in capsys.readouterr().err
    assert not list((repo / ".stika/scorecards").rglob("*.json"))


def test_missing_harness_is_setup_error(tmp_path: Path, monkeypatch, capsys):
    repo = prepared_experiment(tmp_path)
    monkeypatch.setattr("stika.cli.shutil.which", lambda _: None)
    assert main(["evaluate", "--path", str(repo), "--suite", "smoke"]) == 2
    assert "Harness executable not found" in capsys.readouterr().err
    assert not list((repo / ".stika/scorecards").rglob("*.json"))
