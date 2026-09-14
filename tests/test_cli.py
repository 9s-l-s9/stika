import json
import subprocess
import tomllib
from pathlib import Path

from stika.cli import main


def write_skill(root: Path) -> None:
    (root / "SKILL.md").write_text("---\nname: demo-skill\ndescription: A demo skill for tests.\n---\n\nDo the task.\n")


def test_inspect_and_init(tmp_path, capsys):
    write_skill(tmp_path)
    assert main(["inspect", str(tmp_path)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["name"] == "demo-skill"
    assert main(["init", str(tmp_path), "--yes"]) == 0
    assert (tmp_path / ".stika" / "config.toml").is_file()
    assert (tmp_path / ".stika" / "guix" / "channels.scm").is_file()
    config = tomllib.loads((tmp_path / ".stika" / "config.toml").read_text())
    assert config["harnesses"]["fixture"]["command"] == ["stika-harness-fixture"]
    assert config["tracking"]["backend"] == "local"


def test_fixture_run_in_git_repo(tmp_path, capsys):
    write_skill(tmp_path)
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    assert main(["init", str(tmp_path)]) == 0
    capsys.readouterr()
    assert main(["run", "--path", str(tmp_path), "--prompt", "hello world"]) == 0
    assert capsys.readouterr().out.strip() == "hello world"


def test_missing_prompt_is_actionable(tmp_path, capsys, monkeypatch):
    write_skill(tmp_path)
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    assert main(["init", str(tmp_path)]) == 0
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    assert main(["run", "--path", str(tmp_path), "--prompt", ""]) == 2
    assert "Provide --prompt" in capsys.readouterr().err


def test_init_can_generate_safe_codex_profile(tmp_path):
    write_skill(tmp_path)
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    assert main(["init", str(tmp_path), "--codex-model", "gpt-5.6-luna"]) == 0
    config = tomllib.loads((tmp_path / ".stika" / "config.toml").read_text())
    assert config["default_harness"] == "codex"
    assert config["judge_harness"] == "codex"
    assert config["harnesses"]["codex"]["guix"] is False
    assert set(config["harnesses"]["codex"]["allowed_env"]) == {"CODEX_HOME", "HOME"}
    assert config["harnesses"]["codex"]["command"] == ["stika-harness-codex", "--model", "gpt-5.6-luna"]
    assert not any(Path(part).is_absolute() for profile in config["harnesses"].values() for part in profile["command"])
