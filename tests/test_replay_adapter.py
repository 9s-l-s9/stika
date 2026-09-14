import io
import json
from pathlib import Path

import pytest

from stika.adapters.replay import (
    ReplayError,
    case_id_for,
    copy_artifacts,
    main,
    prompt_case_id,
    replay,
)


def _recording(root: Path, *, output: str = "", usage: dict | None = None, artifacts: dict | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    if output:
        (root / "output.txt").write_text(output, encoding="utf-8")
    if usage is not None:
        (root / "usage.json").write_text(json.dumps(usage), encoding="utf-8")
    for name, content in (artifacts or {}).items():
        target = root / "artifacts" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return root


def _request(tmp_path: Path, **overrides) -> dict:
    workspace = overrides.pop("workspace", tmp_path / "workspace")
    if workspace is not None:
        Path(workspace).mkdir(parents=True, exist_ok=True)
    request = {
        "protocol_version": 2,
        "schema_version": 1,
        "run_id": "run-1",
        "role": "candidate",
        "skill_root": str(tmp_path / "skill"),
        "prompt": "Draw the pipeline.",
        "model": "",
        "metadata": {"case_id": "pipeline", "repetition": 1},
        "workspace": None if workspace is None else str(workspace),
        "artifacts": ["diagram.d2"],
    }
    request.update(overrides)
    return request


def _stdin(monkeypatch, request: dict) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(request) + "\n"))


def _events(captured: str) -> list[dict]:
    return [json.loads(line) for line in captured.splitlines() if line.strip()]


def test_replay_copies_artifacts_and_emits_events(monkeypatch, tmp_path: Path, capsys):
    recordings = tmp_path / "recordings"
    _recording(
        recordings / "pipeline" / "1",
        output="wrote the diagram",
        usage={"cost": 0.02, "input_tokens": 120, "output_tokens": 40},
        artifacts={"diagram.d2": "direction: right\n", "notes/summary.md": "# notes\n"},
    )
    request = _request(tmp_path)
    _stdin(monkeypatch, request)
    code = main(["--recordings", str(recordings)])
    captured = capsys.readouterr()
    assert code == 0, captured.err

    workspace = Path(request["workspace"])
    assert (workspace / "diagram.d2").read_text() == "direction: right\n"
    assert (workspace / "notes" / "summary.md").read_text() == "# notes\n"

    events = _events(captured.out)
    assert [event["type"] for event in events] == ["trace", "artifact", "artifact", "result"]
    assert events[0]["name"] == "replay.recording"
    assert events[0]["attributes"]["recording"] == str(recordings / "pipeline" / "1")
    assert events[0]["attributes"]["case_id"] == "pipeline"
    assert {event["path"] for event in events[1:3]} == {"diagram.d2", "notes/summary.md"}
    assert events[3]["output"] == "wrote the diagram"
    assert events[3]["metrics"] == {"replayed": 1.0}
    assert events[3]["usage"] == {"cost": 0.02, "input_tokens": 120.0, "output_tokens": 40.0}


def test_usage_json_is_optional_and_validated(tmp_path: Path):
    recordings = tmp_path / "recordings"
    _recording(recordings / "pipeline" / "1", output="text only")
    result = replay(_request(tmp_path), recordings)
    assert result.usage == {}
    assert result.output == "text only"

    (recordings / "pipeline" / "1" / "usage.json").write_text('{"cost": "free"}', encoding="utf-8")
    with pytest.raises(ReplayError, match="must be a number"):
        replay(_request(tmp_path), recordings)


def test_repetition_directory_wins_over_the_case_level_fallback(tmp_path: Path):
    recordings = tmp_path / "recordings"
    _recording(recordings / "pipeline", output="case-level", artifacts={"diagram.d2": "fallback\n"})
    _recording(recordings / "pipeline" / "2", output="repetition-2", artifacts={"diagram.d2": "second\n"})

    first = replay(_request(tmp_path, metadata={"case_id": "pipeline", "repetition": 1}), recordings)
    assert first.output == "case-level"
    assert first.recording == recordings / "pipeline"

    workspace = tmp_path / "workspace-2"
    second = replay(
        _request(tmp_path, metadata={"case_id": "pipeline", "repetition": 2}, workspace=workspace),
        recordings,
    )
    assert second.output == "repetition-2"
    assert second.recording == recordings / "pipeline" / "2"
    assert (workspace / "diagram.d2").read_text() == "second\n"


def test_case_identity_fallback_order():
    assert case_id_for({"metadata": {"case_id": "a", "case": "b"}, "prompt": "p"}, override="c") == "a"
    assert case_id_for({"metadata": {"case": "b"}, "prompt": "p"}, override="c") == "b"
    assert case_id_for({"metadata": {}, "prompt": "p"}, override="c") == "c"
    assert case_id_for({"prompt": "p"}) == prompt_case_id("p")
    assert prompt_case_id("p") != prompt_case_id("q")


def test_missing_recording_is_tolerated_but_never_looks_like_a_real_run(monkeypatch, tmp_path: Path, capsys):
    recordings = tmp_path / "recordings"
    recordings.mkdir()
    _stdin(monkeypatch, _request(tmp_path))
    code = main(["--recordings", str(recordings)])
    captured = capsys.readouterr()
    assert code == 0
    events = _events(captured.out)
    assert [event["type"] for event in events] == ["trace", "result"]
    assert events[0]["name"] == "replay.missing"
    assert events[1]["output"] == ""
    assert events[1]["metrics"] == {"replayed": 0.0}
    assert "no recording for case 'pipeline'" in captured.err


def test_missing_recording_is_fatal_under_strict(monkeypatch, tmp_path: Path, capsys):
    recordings = tmp_path / "recordings"
    recordings.mkdir()
    _stdin(monkeypatch, _request(tmp_path))
    code = main(["--recordings", str(recordings), "--strict"])
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "replay adapter error" in captured.err
    assert "Traceback" not in captured.err


def test_symlink_leaving_the_recording_is_rejected(tmp_path: Path):
    recordings = tmp_path / "recordings"
    recording = _recording(recordings / "pipeline" / "1", output="x")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("do not copy", encoding="utf-8")
    (recording / "artifacts").mkdir(exist_ok=True)
    (recording / "artifacts" / "escape").symlink_to(outside, target_is_directory=True)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with pytest.raises(ReplayError, match="symlink leaving the recording"):
        copy_artifacts(recording, str(workspace))
    assert not (workspace / "escape").exists()


def test_workspace_escape_through_a_symlinked_destination_is_rejected(tmp_path: Path):
    recordings = tmp_path / "recordings"
    recording = _recording(recordings / "pipeline" / "1", artifacts={"nested/diagram.d2": "x\n"})
    outside = tmp_path / "outside"
    outside.mkdir()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    # A workspace that already contains a symlinked directory must not become a
    # write channel out of the workspace.
    (workspace / "nested").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ReplayError, match="outside the workspace"):
        copy_artifacts(recording, str(workspace))
    assert not (outside / "diagram.d2").exists()


def test_case_id_with_a_path_separator_is_rejected(tmp_path: Path):
    recordings = tmp_path / "recordings"
    recordings.mkdir()
    request = _request(tmp_path, metadata={"case_id": "../escape"})
    with pytest.raises(ReplayError, match="single directory name"):
        replay(request, recordings)


def test_replay_without_a_workspace_still_reports_output(tmp_path: Path):
    recordings = tmp_path / "recordings"
    _recording(recordings / "pipeline" / "1", output="text", artifacts={"diagram.d2": "x\n"})
    result = replay(_request(tmp_path, workspace=None), recordings)
    assert result.output == "text"
    assert result.artifacts == []
    assert result.replayed is True


def test_relative_recordings_resolve_against_the_skill_root(tmp_path: Path) -> None:
    """The adapter runs inside a temporary workspace, so cwd is never the repo.

    Resolving against ``skill_root`` is what lets a committed configuration name
    its recordings without an absolute, machine-specific path.
    """

    from stika.adapters.replay import recordings_root

    skill = tmp_path / "skill"
    (skill / "evals" / "recordings").mkdir(parents=True)
    request = {"skill_root": str(skill), "workspace": str(tmp_path / "ws")}
    assert recordings_root("evals/recordings", request) == skill / "evals" / "recordings"
    assert recordings_root(str(tmp_path / "elsewhere"), request) == tmp_path / "elsewhere"
    assert recordings_root("evals/recordings", {}) == Path("evals/recordings")
