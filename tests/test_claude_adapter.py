import io
import json
import os
import stat
from pathlib import Path

import pytest

from stika.adapters.claude import (
    DEFAULT_PERMISSION_MODE,
    _extract_output,
    _extract_usage,
    build_claude_command,
    build_prompt,
    main,
)


FAKE_CLAUDE = """#!/usr/bin/env python3
import json
import pathlib
import sys

pathlib.Path("argv.json").write_text(json.dumps(sys.argv[1:]))
pathlib.Path("prompt.txt").write_text(sys.stdin.read())
pathlib.Path("diagram.d2").write_text("direction: right\\n")
print(json.dumps({"type": "system", "subtype": "init", "cwd": "."}))
print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "thinking"}]}}))
print(json.dumps({
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "wrote the diagram",
    "total_cost_usd": 0.0123,
    "usage": {"input_tokens": 120, "output_tokens": 40, "cache_read_input_tokens": 7},
}))
print("diagnostic", file=sys.stderr)
"""


def _fake_executable(tmp_path: Path) -> Path:
    script = tmp_path / "fake-claude"
    script.write_text(FAKE_CLAUDE)
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


def _stdin(monkeypatch, request: dict) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(request) + "\n"))


def _events(captured: str) -> list[dict]:
    return [json.loads(line) for line in captured.splitlines() if line.strip()]


def test_build_claude_command():
    assert build_claude_command("opus", executable="claude-test") == [
        "claude-test",
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        "opus",
        "--permission-mode",
        DEFAULT_PERMISSION_MODE,
    ]


def test_build_claude_command_without_model_and_with_extra_args():
    command = build_claude_command(
        "",
        executable="claude-test",
        permission_mode="plan",
        add_dirs=("/work",),
        extra_args=("--allowed-tools", "Read,Write"),
    )
    assert "--model" not in command
    assert command[-6:] == ["--permission-mode", "plan", "--add-dir", "/work", "--allowed-tools", "Read,Write"]


def test_candidate_prompt_names_skill_workspace_and_artifacts():
    prompt = build_prompt(
        {
            "role": "candidate",
            "skill_root": "/skills/diagram",
            "prompt": "Draw the pipeline.",
            "workspace": "/tmp/task",
            "artifacts": ["diagram.d2", "notes/summary.md"],
        }
    )
    assert "Agent Skill located at /skills/diagram" in prompt
    assert "Read SKILL.md completely" in prompt
    assert "Do not modify the skill or repository." in prompt
    assert "/tmp/task" in prompt
    assert "diagram.d2" in prompt and "notes/summary.md" in prompt
    assert prompt.rstrip().endswith("Draw the pipeline.")


def test_candidate_prompt_tolerates_a_v1_request_without_workspace():
    prompt = build_prompt({"role": "candidate", "skill_root": "/skills/diagram", "prompt": "Do it."})
    assert "workspace" not in prompt.lower()
    assert "Agent Skill located at /skills/diagram" in prompt


def test_no_skill_prompt_hides_the_skill_entirely():
    request = {
        "role": "candidate",
        "skill_root": "/skills/diagram",
        "prompt": "Draw the pipeline.",
        "workspace": "/tmp/task",
        "artifacts": ["diagram.d2"],
    }
    prompt = build_prompt(request, include_skill=False)
    assert "skill" not in prompt.lower()
    assert "SKILL.md" not in prompt
    assert "/skills/diagram" not in prompt
    assert "diagram" not in prompt.replace("diagram.d2", "")
    # The control arm keeps the workspace contract identical.
    assert "/tmp/task" in prompt and "diagram.d2" in prompt


def test_judge_prompt_does_not_activate_the_candidate_skill():
    prompt = build_prompt({"role": "judge", "skill_root": "/skills/diagram", "prompt": "Score this."})
    assert prompt.startswith("Act as an impartial evaluation judge. Return only the requested score.")
    assert "SKILL.md" not in prompt


def test_extract_output_and_usage_from_a_realistic_stream():
    stream = "\n".join(
        [
            json.dumps({"type": "system", "subtype": "init", "session_id": "abc"}),
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "Let me look."}],
                        "usage": {"input_tokens": 10, "output_tokens": 2},
                    },
                }
            ),
            json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}}),
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"content": [{"type": "text", "text": "Done."}]},
                }
            ),
            json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "result": "Final answer.",
                    "total_cost_usd": 0.042,
                    "usage": {
                        "input_tokens": 120,
                        "output_tokens": 40,
                        "cache_read_input_tokens": 900,
                        "cache_creation_input_tokens": 30,
                    },
                }
            ),
        ]
    )
    assert _extract_output(stream) == "Final answer."
    assert _extract_usage(stream) == {
        "input_tokens": 120.0,
        "output_tokens": 40.0,
        "cache_read_input_tokens": 900.0,
        "cache_creation_input_tokens": 30.0,
        "tokens": 160.0,
        "cost": 0.042,
    }


def test_extract_output_falls_back_to_the_last_assistant_message():
    stream = "\n".join(
        [
            json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "first"}]}}),
            json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "second"}]}}),
        ]
    )
    assert _extract_output(stream) == "second"
    # Without a result event, per-message usage is summed instead.
    assert _extract_usage(stream) == {}


def test_extract_usage_sums_per_message_usage_without_a_result_event():
    stream = "\n".join(
        [
            json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 5, "output_tokens": 1}}}),
            json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 7, "output_tokens": 3}}}),
        ]
    )
    assert _extract_usage(stream) == {"input_tokens": 12.0, "output_tokens": 4.0, "tokens": 16.0}


def test_error_events_become_failures():
    with pytest.raises(RuntimeError, match="credit balance"):
        _extract_output(json.dumps({"type": "error", "error": "credit balance too low"}) + "\n")
    failed = json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True})
    with pytest.raises(RuntimeError, match="error_during_execution"):
        _extract_output(failed + "\n")


def test_plain_text_output_is_used_when_nothing_parses_as_json():
    assert _extract_output("just a plain answer\n") == "just a plain answer"
    assert _extract_usage("just a plain answer\n") == {}


def test_missing_executable_reports_cleanly(monkeypatch, tmp_path: Path, capsys):
    _stdin(monkeypatch, {"role": "candidate", "skill_root": "/skills/x", "prompt": "hi"})
    code = main(["--executable", str(tmp_path / "no-such-claude")])
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "claude adapter error" in captured.err
    assert "Traceback" not in captured.err


def test_main_end_to_end_against_a_fake_cli(monkeypatch, tmp_path: Path, capsys):
    executable = _fake_executable(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    request = {
        "protocol_version": 2,
        "schema_version": 1,
        "run_id": "run-1",
        "role": "candidate",
        "skill_root": str(tmp_path / "skill"),
        "prompt": "Draw the pipeline.",
        "model": "opus",
        "metadata": {"case_id": "pipeline"},
        "workspace": str(workspace),
        "artifacts": ["diagram.d2", "never-written.md"],
    }
    _stdin(monkeypatch, request)
    code = main(["--executable", str(executable), "--model", "opus", "--allow-tool", "Read", "--allow-tool", "Write"])
    captured = capsys.readouterr()
    assert code == 0, captured.err

    events = _events(captured.out)
    assert [event["type"] for event in events] == ["trace", "artifact", "result"]
    assert events[0]["name"] == "claude.request"
    assert events[0]["attributes"]["workspace"] == str(workspace)
    assert events[0]["attributes"]["skill_prompt"] is True
    # Only the artifact that really exists is announced.
    assert events[1] == {"path": "diagram.d2", "type": "artifact"}
    assert events[2]["output"] == "wrote the diagram"
    assert events[2]["usage"]["tokens"] == 160.0
    assert events[2]["usage"]["cost"] == 0.0123
    assert "diagnostic" in captured.err

    argv = json.loads((workspace / "argv.json").read_text())
    assert argv[:5] == ["-p", "--output-format", "stream-json", "--verbose", "--model"]
    assert "--permission-mode" in argv and argv[argv.index("--permission-mode") + 1] == DEFAULT_PERMISSION_MODE
    assert argv[argv.index("--add-dir") + 1] == str(workspace)
    assert argv[argv.index("--allowed-tools") + 1] == "Read,Write"
    # The prompt travels on stdin, not argv.
    prompt = (workspace / "prompt.txt").read_text()
    assert "Draw the pipeline." in prompt
    assert not any("Draw the pipeline." in arg for arg in argv)
    assert os.fspath(workspace) in prompt
