from types import SimpleNamespace


import pytest

from stika.errors import CommandError
from stika.guix import GuixSpec, build_guix_command, exclusive_guix_run, restricted_environment, run_guix


def test_build_guix_command_pins_and_limits_container(tmp_path):
    command = build_guix_command(
        GuixSpec(
            workspace=tmp_path,
            command=("agent", "--prompt", "hello"),
            channels=tmp_path / "channels.scm",
            manifest=tmp_path / "manifest.scm",
            network=True,
            allowed_env=("Z_SECRET", "A_TOKEN"),
        )
    )
    assert command[:3] == ["guix", "time-machine", f"--channels={tmp_path}/channels.scm"]
    assert "--container" in command
    assert "--network" in command
    assert command.count("--max-jobs=0") == 2
    assert command.count("--cores=1") == 2
    assert command.count("--no-offload") == 2
    assert f"--share={tmp_path}=/workspace" in command
    assert command.index("--preserve=A_TOKEN") < command.index("--preserve=Z_SECRET")
    assert command[-3:] == ["agent", "--prompt", "hello"]


def test_restricted_environment_only_keeps_named_variables():
    assert restricted_environment(("TOKEN",), {"PATH": "/bin", "TOKEN": "x", "SECRET": "no"}) == {
        "PATH": "/bin",
        "TOKEN": "x",
    }


def test_run_guix_returns_captured_result(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "stika.guix.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="ok\n", stderr=""),
    )
    result = run_guix(GuixSpec(tmp_path, ("true",), guix="fake-guix"))
    assert result.stdout == "ok\n"
    assert result.command[0] == "fake-guix"


def test_guix_runs_are_exclusive(tmp_path):
    lock = tmp_path / "guix.lock"
    with exclusive_guix_run(lock):
        with pytest.raises(CommandError, match="already active"):
            with exclusive_guix_run(lock):
                pass


def test_resource_limits_are_configurable(tmp_path):
    command = build_guix_command(GuixSpec(tmp_path, ("true",), max_jobs=2, cores=3))
    assert "--max-jobs=2" in command
    assert "--cores=3" in command
