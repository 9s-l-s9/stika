from types import SimpleNamespace

from stika.adapters.codex import _extract_output, _extract_usage, build_codex_command, run_codex


def test_build_codex_command():
    assert build_codex_command("luna", executable="codex-test") == [
        "codex-test",
        "exec",
        "--json",
        "--skip-git-repo-check",
        "--model",
        "luna",
    ]


def test_extract_codex_json_and_plain_output():
    assert _extract_output('{"type":"message","text":"hello"}\n') == "hello"
    assert _extract_output("plain response\n") == "plain response"
    assert _extract_output('{"type":"item.completed","item":{"type":"agent_message","text":"nested"}}\n') == "nested"


def test_extract_usage_from_turn_completed():
    raw = '{"type":"turn.started"}\n{"type":"turn.completed","usage":{"input_tokens":100,"cached_input_tokens":40,"output_tokens":5}}\n'
    assert _extract_usage(raw) == {"input_tokens": 100.0, "cached_input_tokens": 40.0, "output_tokens": 5.0, "tokens": 105.0}
    assert _extract_usage("plain\n") == {}


def test_run_codex_is_a_subprocess_bridge(monkeypatch):
    captured = {}
    def fake_run(args, **kwargs):
        captured["args"] = args
        return SimpleNamespace(returncode=0, stdout='{"text":"ok"}\n', stderr="")
    monkeypatch.setattr(
        "stika.adapters.codex.subprocess.run",
        fake_run,
    )
    output, stderr, usage = run_codex(
        {"prompt": "hi", "skill_root": "/skill", "role": "candidate"},
        model="luna",
        executable="codex-test",
        extra_args=("--sandbox", "read-only", "--ephemeral"),
    )
    assert output == "ok"
    assert stderr == ""
    assert usage == {}
    assert captured["args"][-1].startswith("You are executing the Agent Skill located at /skill")
    assert "--sandbox" in captured["args"]


def test_judge_does_not_activate_candidate_skill(monkeypatch):
    captured = {}
    def fake_run(args, **kwargs):
        captured["args"] = args
        return SimpleNamespace(returncode=0, stdout='{"text":"1"}\n', stderr="")
    monkeypatch.setattr("stika.adapters.codex.subprocess.run", fake_run)
    output, _, _ = run_codex({"prompt": "score this", "skill_root": "/skill", "role": "judge"})
    assert output == "1"
    assert "impartial evaluation judge" in captured["args"][-1]
    assert "Read SKILL.md" not in captured["args"][-1]
