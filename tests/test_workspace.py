import json
import subprocess
import sys
from pathlib import Path

import pytest

from stika.cli import main
from stika.errors import ValidationError
from stika.evaluation import (
    aggregate_results,
    build_scorecard,
    evaluate_suite,
    load_suite,
    suite_uses_workspace,
)
from stika.workspace import WorkspaceProvider, list_evidence, safe_relative


def suite_from(tmp_path: Path, payload: dict, name: str = "suite.json"):
    target = tmp_path / name
    target.write_text(json.dumps(payload), encoding="utf-8")
    return load_suite(target)


def artifact_suite(tmp_path: Path, **case_overrides):
    case = {
        "id": "draw",
        "prompt": "make a file",
        "fixtures": "fixtures/draw",
        "artifacts": ["out.txt"],
        "graders": [{"id": "wrote", "type": "file", "path": "out.txt", "contains": "hello"}],
    }
    case.update(case_overrides)
    return suite_from(tmp_path, {"id": "art", "primary_metric": "wrote", "cases": [case]})


def prepare_fixtures(root: Path, name: str = "draw", **files: str) -> Path:
    directory = root / "fixtures" / name
    directory.mkdir(parents=True, exist_ok=True)
    for filename, contents in (files or {"brief.md": "Draw something."}).items():
        (directory / filename).write_text(contents, encoding="utf-8")
    return directory


# --------------------------------------------------------------------------- paths


@pytest.mark.parametrize("value", ["/etc/passwd", "../escape", "a/../../b", "~/secret", "", "   "])
def test_safe_relative_rejects_paths_that_leave_the_workspace(value: str):
    with pytest.raises(ValidationError):
        safe_relative(value, where="case.artifacts")


def test_safe_relative_accepts_nested_relative_paths():
    assert safe_relative("build/diagram.svg", where="x").as_posix() == "build/diagram.svg"


# --------------------------------------------------------------------------- provider


def test_each_repetition_gets_a_fresh_workspace_seeded_from_fixtures(tmp_path: Path):
    prepare_fixtures(tmp_path, brief="brief.md")
    prepare_fixtures(tmp_path, **{"brief.md": "Draw something."})
    suite = artifact_suite(tmp_path, repetitions=2)
    provider = WorkspaceProvider(side="candidate", fixtures_root=tmp_path, evidence_root=tmp_path / "evidence")
    case = suite.cases[0]
    seen = []
    for repetition in (1, 2):
        with provider.open(case, repetition) as workspace:
            assert (workspace.root / "brief.md").read_text() == "Draw something."
            # Nothing a previous repetition wrote may still be present.
            assert not (workspace.root / "leftover").exists()
            (workspace.root / "leftover").write_text("x")
            seen.append(workspace.root)
        assert not workspace.root.exists()  # the workspace itself is temporary
    assert seen[0] != seen[1]


def test_declared_artifacts_are_retained_after_the_workspace_is_removed(tmp_path: Path):
    prepare_fixtures(tmp_path)
    suite = suite_from(tmp_path, {
        "id": "art", "primary_metric": "overall",
        "cases": [{"id": "draw", "prompt": "p", "artifacts": ["out.txt", "never.svg"], "graders": []}],
    })
    evidence_root = tmp_path / "evidence"
    provider = WorkspaceProvider(side="candidate", fixtures_root=tmp_path, evidence_root=evidence_root)
    with provider.open(suite.cases[0], 1) as workspace:
        (workspace.root / "out.txt").write_text("hello", encoding="utf-8")
        produced, missing = workspace.collect()
        workspace.write_evidence(output="done", record={"status": "ok"})
        retained = workspace.evidence
    assert produced == ("out.txt",) and missing == ("never.svg",)
    assert not workspace.root.exists()
    assert (retained / "artifacts" / "out.txt").read_text() == "hello"
    assert (retained / "output.txt").read_text() == "done"
    record = json.loads((retained / "run.json").read_text())
    assert record["missing_artifacts"] == ["never.svg"] and record["status"] == "ok"
    listed = list_evidence(evidence_root)
    assert len(listed) == 1 and listed[0]["case_id"] == "draw"


def test_missing_fixture_directory_is_a_setup_error(tmp_path: Path):
    suite = artifact_suite(tmp_path, fixtures="fixtures/absent")
    provider = WorkspaceProvider(side="candidate", fixtures_root=tmp_path)
    with pytest.raises(ValidationError, match="not a directory"):
        with provider.open(suite.cases[0], 1):
            pass


# --------------------------------------------------------------------------- suite wiring


def test_suite_uses_workspace_detects_every_trigger(tmp_path: Path):
    plain = suite_from(tmp_path, {"id": "p", "primary_metric": "overall",
                                  "cases": [{"id": "c", "prompt": "p", "graders": []}]}, name="plain.json")
    assert suite_uses_workspace(plain) is False
    assert suite_uses_workspace(artifact_suite(tmp_path)) is True
    by_command = suite_from(tmp_path, {"id": "c", "primary_metric": "overall", "cases": [
        {"id": "c", "prompt": "p", "graders": [
            {"id": "g", "type": "command", "command": ["true", "{workspace}"]}]}]}, name="cmd.json")
    assert suite_uses_workspace(by_command) is True


def test_declaring_artifacts_without_a_workspace_is_refused(tmp_path: Path):
    prepare_fixtures(tmp_path)
    suite = artifact_suite(tmp_path)
    with pytest.raises(ValidationError, match="no task workspace"):
        evaluate_suite(suite, lambda case: "out", root=tmp_path)


def test_agent_writes_an_artifact_and_a_file_grader_checks_it(tmp_path: Path):
    prepare_fixtures(tmp_path, **{"brief.md": "Say hello in out.txt"})
    suite = artifact_suite(tmp_path)
    provider = WorkspaceProvider(side="candidate", fixtures_root=tmp_path, evidence_root=tmp_path / "evidence")

    def runner(case, repetition, workspace):
        assert (workspace.root / "brief.md").is_file()  # fixtures are visible to the agent
        (workspace.root / "out.txt").write_text("hello there", encoding="utf-8")
        return "wrote out.txt"

    results = evaluate_suite(suite, runner, workspaces=provider, root=tmp_path)
    assert results[0].status == "ok"
    assert results[0].scores == {"wrote": 1.0}
    assert results[0].produced_artifacts == ("out.txt",)
    assert aggregate_results(results)["overall"] == 1.0


def test_file_grader_scores_zero_when_the_agent_produced_nothing(tmp_path: Path):
    prepare_fixtures(tmp_path)
    suite = artifact_suite(tmp_path)
    provider = WorkspaceProvider(side="candidate", fixtures_root=tmp_path, evidence_root=tmp_path / "evidence")
    results = evaluate_suite(suite, lambda case: "I forgot", workspaces=provider, root=tmp_path)
    assert results[0].status == "ok"  # the agent ran; it simply did the task badly
    assert results[0].scores == {"wrote": 0.0}
    assert results[0].missing_artifacts == ("out.txt",)


def test_one_case_cannot_leak_state_into_the_next(tmp_path: Path):
    prepare_fixtures(tmp_path, "a", **{"brief.md": "a"})
    prepare_fixtures(tmp_path, "b", **{"brief.md": "b"})
    suite = suite_from(tmp_path, {"id": "leak", "primary_metric": "clean", "cases": [
        {"id": "first", "prompt": "p", "fixtures": "fixtures/a", "artifacts": ["mine.txt"],
         "graders": [{"id": "clean", "type": "file", "path": "mine.txt"}]},
        {"id": "second", "prompt": "p", "fixtures": "fixtures/b", "artifacts": ["mine.txt"],
         "graders": [{"id": "clean", "type": "file", "path": "mine.txt"}]},
    ]}, name="leak.json")
    provider = WorkspaceProvider(side="candidate", fixtures_root=tmp_path, evidence_root=tmp_path / "evidence")
    seen: list[str] = []

    def runner(case, repetition, workspace):
        seen.append((workspace.root / "brief.md").read_text())
        assert sorted(p.name for p in workspace.root.iterdir()) == ["brief.md"]
        (workspace.root / "mine.txt").write_text(case.id, encoding="utf-8")
        return case.id

    results = evaluate_suite(suite, runner, workspaces=provider, root=tmp_path)
    assert seen == ["a", "b"]
    assert [r.scores["clean"] for r in results] == [1.0, 1.0]


# --------------------------------------------------------------------------- command graders


def checker(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "checker.py"
    script.write_text("import json, os, sys\n" + body, encoding="utf-8")
    return script


def command_suite(tmp_path: Path, script: Path, *, scoring: str = "json"):
    return suite_from(tmp_path, {
        "id": "cmd", "primary_metric": "check",
        "cases": [{
            "id": "draw", "prompt": "p", "artifacts": ["out.txt"],
            "graders": [{
                "id": "check", "type": "command", "scoring": scoring,
                "command": [sys.executable, str(script), "--workspace", "{workspace}", "--case", "{case_id}"],
            }],
        }],
    }, name=f"cmd-{scoring}.json")


def run_command_suite(tmp_path: Path, suite, *, write: str | None = "hello"):
    provider = WorkspaceProvider(side="candidate", fixtures_root=tmp_path, evidence_root=tmp_path / "evidence")

    def runner(case, repetition, workspace):
        if write is not None:
            (workspace.root / "out.txt").write_text(write, encoding="utf-8")
        return "done"

    return evaluate_suite(suite, runner, workspaces=provider, root=tmp_path, allow_command_graders=True)


def test_command_grader_receives_the_workspace_and_returns_a_fractional_score(tmp_path: Path):
    script = checker(tmp_path, """
workspace = sys.argv[sys.argv.index("--workspace") + 1]
case = sys.argv[sys.argv.index("--case") + 1]
text = open(os.path.join(workspace, "out.txt")).read()
assert case == "draw", case
assert os.environ["STIKA_WORKSPACE"] == workspace
assert os.environ["STIKA_CASE_ID"] == "draw"
assert os.environ["STIKA_SIDE"] == "candidate"
assert sys.stdin.read() == "done"
print(json.dumps({"score": 0.75 if "hello" in text else 0.0, "check": "demo"}))
""")
    results = run_command_suite(tmp_path, command_suite(tmp_path, script))
    assert results[0].status == "ok"
    assert results[0].scores == {"check": 0.75}


@pytest.mark.parametrize("emitted", ['{"score": 1.5}', '{"score": "high"}', "not json at all", '{"detail": {}}'])
def test_malformed_command_grader_scores_are_measurement_failures(tmp_path: Path, emitted: str):
    script = checker(tmp_path, f"sys.stdin.read()\nprint({emitted!r})\n")
    results = run_command_suite(tmp_path, command_suite(tmp_path, script))
    assert results[0].status == "grader_failed"
    assert aggregate_results(results)["invalid_rate"] == 1.0
    # The unmeasurable case leaves no score behind that could be read as quality.
    assert aggregate_results(results)["overall"] == 0.0
    assert "check" not in aggregate_results(results)


def test_command_grader_that_exits_nonzero_under_json_scoring_is_a_measurement_failure(tmp_path: Path):
    script = checker(tmp_path, "sys.stdin.read()\nprint('exploded', file=sys.stderr)\nsys.exit(4)\n")
    results = run_command_suite(tmp_path, command_suite(tmp_path, script))
    assert results[0].status == "grader_failed"
    assert "exploded" in (results[0].error or "")


def test_command_grader_returncode_scoring_still_treats_failure_as_a_zero(tmp_path: Path):
    script = checker(tmp_path, "sys.stdin.read()\nsys.exit(1)\n")
    results = run_command_suite(tmp_path, command_suite(tmp_path, script, scoring="returncode"))
    assert results[0].status == "ok"
    assert results[0].scores == {"check": 0.0}


def test_unknown_placeholder_values_are_reported_rather_than_substituted_blank(tmp_path: Path):
    suite = suite_from(tmp_path, {
        "id": "cmd", "primary_metric": "check",
        "cases": [{"id": "c", "prompt": "p", "artifacts": ["out.txt"], "graders": [
            {"id": "check", "type": "command", "command": ["true", "{root}"]}]}],
    }, name="ph.json")
    provider = WorkspaceProvider(side="candidate", fixtures_root=tmp_path)
    results = evaluate_suite(suite, lambda c: "x", workspaces=provider, allow_command_graders=True)
    assert results[0].status == "grader_failed"
    assert "{root}" in (results[0].error or "")


# --------------------------------------------------------------------------- end to end


AGENT = '''\
import json, os, sys
request = json.loads(sys.stdin.readline())
workspace = request["workspace"]
brief = open(os.path.join(workspace, "brief.md")).read().strip()
open(os.path.join(workspace, "out.txt"), "w").write(brief.upper())
print(json.dumps({"type": "artifact", "path": "out.txt"}))
print(json.dumps({"type": "result", "output": "wrote out.txt", "usage": {"cost": 0.01, "tokens": 12}}))
'''


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, text=True, capture_output=True).stdout.strip()


def artifact_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "diagram-skill"
    repo.mkdir()
    (repo / "SKILL.md").write_text("---\nname: demo-skill\ndescription: Produce a file.\n---\n\nWrite out.txt.\n")
    agent = repo / "agent.py"
    agent.write_text(AGENT, encoding="utf-8")
    prepare_fixtures(repo, **{"brief.md": "hello world"})
    git(repo, "init")
    git(repo, "config", "user.name", "Stika Tests")
    git(repo, "config", "user.email", "stika@example.invalid")
    assert main(["init", str(repo)]) == 0
    config = repo / ".stika" / "config.toml"
    config.write_text(
        config.read_text().replace(
            'command = ["stika-harness-fixture"]',
            f'command = ["{sys.executable}", "{agent}"]',
        )
    )
    suite = {
        "id": "art", "primary_metric": "wrote",
        "cases": [{
            "id": "draw", "prompt": "Write out.txt", "fixtures": "fixtures/draw", "artifacts": ["out.txt"],
            "graders": [{"id": "wrote", "type": "file", "path": "out.txt", "contains": "HELLO WORLD"}],
        }],
        "gates": [{"metric": "wrote", "threshold": 1}],
    }
    (repo / ".stika" / "evals" / "art.json").write_text(json.dumps(suite))
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Initial skill")
    return repo


def test_artifact_experiment_end_to_end(tmp_path: Path, capsys):
    repo = artifact_repo(tmp_path)
    assert main(["hypothesis", "louder", "--expect", "shouting improves wrote", "--path", str(repo)]) == 0
    assert main(["evaluate", "--path", str(repo), "--suite", "art"]) == 0
    card = json.loads(next((repo / ".stika/scorecards/art").glob("*.json")).read_text())
    assert card["primary"] == {"baseline": 1.0, "candidate": 1.0, "delta": 0.0, "improved": None}
    assert card["validity"]["complete"] is True
    assert card["cases"]["candidate"][0]["artifacts"] == {"produced": ["out.txt"], "missing": []}
    assert card["metrics"]["candidate"]["cost"] == 0.01
    assert card["provenance"]["evidence"].startswith("runs/")
    assert card["provenance"]["protocol_version"] == 2
    # Raw task content never reaches the committed scorecard.
    assert "hello world" not in json.dumps(card).lower()

    evidence = repo / ".git" / "stika" / card["provenance"]["evidence"]
    assert (evidence / "candidate" / "draw" / "1" / "artifacts" / "out.txt").read_text() == "HELLO WORLD"
    assert (evidence / "baseline" / "draw" / "1" / "output.txt").read_text() == "wrote out.txt"
    # The skill source is untouched by a run that writes files: only Stika's own
    # new records appear, and no tracked file is modified.
    status = git(repo, "status", "--porcelain", "--untracked-files=all").splitlines()
    assert all(line.startswith("?? .stika/") for line in status), status

    capsys.readouterr()
    assert main(["evidence", "--path", str(repo), "--experiment", card["provenance"]["evidence"].split("/")[-1]]) == 0
    listing = capsys.readouterr().out
    assert "draw#1" in listing and "out.txt" in listing and "candidate" in listing


ECHO_METADATA = '''\
import json, sys
request = json.loads(sys.stdin.readline())
print(json.dumps({"type": "result", "output": json.dumps(request["metadata"], sort_keys=True)}))
'''


def test_case_identity_reaches_the_harness_with_and_without_a_workspace(tmp_path: Path):
    """Adapters that key off the case (replay, per-case tooling) need its id.

    It must arrive for text-only suites too, where there is no workspace to
    carry it.
    """

    repo = artifact_repo(tmp_path)
    (repo / "agent.py").write_text(ECHO_METADATA, encoding="utf-8")
    for suite_id, extra in (("text", {}), ("art2", {"artifacts": ["out.txt"], "fixtures": "fixtures/draw"})):
        case = {"id": "one", "prompt": "p", "repetitions": 2,
                "graders": [{"id": "said", "type": "contains", "value": '"case_id": "one"'}], **extra}
        (repo / ".stika" / "evals" / f"{suite_id}.json").write_text(
            json.dumps({"id": suite_id, "primary_metric": "said", "cases": [case]})
        )
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Echo suites")
    assert main(["hypothesis", "identity", "--expect", "identity travels", "--path", str(repo)]) == 0
    for suite_id in ("text", "art2"):
        assert main(["evaluate", "--path", str(repo), "--suite", suite_id]) == 0
        card = json.loads(next((repo / f".stika/scorecards/{suite_id}").glob("*.json")).read_text())
        assert card["metrics"]["candidate"]["said"] == 1.0, suite_id
    evidence = repo / ".git" / "stika" / card["provenance"]["evidence"]
    metadata = json.loads((evidence / "candidate" / "one" / "2" / "output.txt").read_text())
    assert metadata["case_id"] == "one" and metadata["repetition"] == 2 and metadata["side"] == "candidate"


def test_experiment_without_artifacts_creates_no_workspace(tmp_path: Path):
    repo = artifact_repo(tmp_path)
    suite = {"id": "text", "primary_metric": "said",
             "cases": [{"id": "one", "prompt": "p", "graders": [{"id": "said", "type": "contains", "value": "wrote"}]}]}
    (repo / ".stika" / "evals" / "text.json").write_text(json.dumps(suite))
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Text suite")
    assert main(["hypothesis", "text-only", "--expect", "nothing changes", "--path", str(repo)]) == 0
    assert main(["evaluate", "--path", str(repo), "--suite", "text"]) == 0
    card = json.loads(next((repo / ".stika/scorecards/text").glob("*.json")).read_text())
    assert "evidence" not in card["provenance"]
    assert not (repo / ".git" / "stika" / "runs").exists()


def test_a_wholly_unmeasurable_side_is_a_setup_failure_not_a_score(tmp_path: Path):
    """The realistic case: the grader's tool is not installed at all.

    Scoring that as zero would read as "the skill produced nothing useful",
    which is precisely the misreading the failure taxonomy exists to prevent.
    """

    from stika.evaluation import build_scorecard

    script = checker(tmp_path, "sys.stdin.read()\nsys.exit(9)\n")
    suite = command_suite(tmp_path, script)
    results = run_command_suite(tmp_path, suite)
    assert all(r.status == "grader_failed" for r in results)
    with pytest.raises(ValidationError, match="setup failure, not a result"):
        build_scorecard(suite, results, results)
