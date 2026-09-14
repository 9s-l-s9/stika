"""Loading and initialization of per-skill Stika configuration."""

from __future__ import annotations

import shlex
import shutil
from pathlib import Path
from typing import Any

import tomllib

from .errors import ConfigError
from .models import HarnessProfile, StikaConfig
from .util import run_command


CONFIG_DIR = ".stika"
CONFIG_FILE = "config.toml"
TRACKING_BACKENDS = ("local", "mlflow")
FIXTURE_HARNESS_COMMAND = ("stika-harness-fixture",)
CODEX_HARNESS_COMMAND = ("stika-harness-codex",)


def config_path(skill_root: str | Path) -> Path:
    path = Path(skill_root)
    return path if path.name == CONFIG_FILE and path.is_file() else path / CONFIG_DIR / CONFIG_FILE


def _as_command(value: Any, *, key: str) -> tuple[str, ...]:
    if isinstance(value, str):
        command = tuple(shlex.split(value))
    elif isinstance(value, list) and all(isinstance(item, str) for item in value):
        command = tuple(value)
    else:
        raise ConfigError(f"{key} must be a command string or list of strings")
    if not command:
        raise ConfigError(f"{key} cannot be empty")
    return command


def _profile(name: str, data: Any) -> HarnessProfile:
    if not isinstance(data, dict):
        raise ConfigError(f"harnesses.{name} must be a table")
    command = _as_command(data.get("command"), key=f"harnesses.{name}.command")
    timeout = data.get("timeout", 600)
    if not isinstance(timeout, int) or timeout <= 0:
        raise ConfigError(f"harnesses.{name}.timeout must be a positive integer")
    allowed_env = data.get("allowed_env", data.get("allowed-env", []))
    if not isinstance(allowed_env, list) or not all(isinstance(item, str) for item in allowed_env):
        raise ConfigError(f"harnesses.{name}.allowed_env must be a list of strings")
    model = data.get("model", "")
    if not isinstance(model, str):
        raise ConfigError(f"harnesses.{name}.model must be a string")
    network = data.get("network", True)
    guix = data.get("guix", True)
    if not isinstance(network, bool) or not isinstance(guix, bool):
        raise ConfigError(f"harnesses.{name}.network and guix must be booleans")
    return HarnessProfile(command=command, model=model, timeout=timeout, network=network, allowed_env=tuple(allowed_env), guix=guix)


def load_config(path: str | Path) -> StikaConfig:
    """Load and validate ``.stika/config.toml``."""

    file = config_path(path)
    if not file.is_file():
        raise ConfigError(f"Stika configuration not found: {file}")
    try:
        data = tomllib.loads(file.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Invalid Stika configuration {file}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"Invalid Stika configuration {file}: expected a table")
    version = data.get("version", 1)
    if version != 1:
        raise ConfigError(f"Unsupported Stika config version: {version}")
    skill_path = data.get("skill_path", ".")
    if not isinstance(skill_path, str):
        raise ConfigError("skill_path must be a string")
    harnesses_data = data.get("harnesses", {})
    if not isinstance(harnesses_data, dict) or not harnesses_data:
        raise ConfigError("harnesses must contain at least one profile")
    harnesses = {name: _profile(name, value) for name, value in harnesses_data.items()}
    default = data.get("default_harness", next(iter(harnesses)))
    if not isinstance(default, str) or default not in harnesses:
        raise ConfigError(f"default_harness must name one of: {', '.join(harnesses)}")
    judge = data.get("judge_harness")
    if judge is not None and (not isinstance(judge, str) or judge not in harnesses):
        raise ConfigError("judge_harness must name an existing harness or be omitted")
    tracking = data.get("tracking", {})
    if not isinstance(tracking, dict):
        raise ConfigError("tracking must be a table")
    backend = tracking.get("backend", "local")
    if backend not in TRACKING_BACKENDS:
        raise ConfigError(f"tracking.backend must be one of: {', '.join(TRACKING_BACKENDS)}")
    return StikaConfig(
        version=version,
        skill_path=skill_path,
        harnesses=harnesses,
        default_harness=default,
        judge_harness=judge,
        tracking_backend=backend,
    )


def _toml_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def write_config(file: str | Path, config: StikaConfig) -> Path:
    """Write a minimal deterministic TOML configuration."""

    target = Path(file)
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"version = {config.version}", f"skill_path = {_toml_string(config.skill_path)}", f"default_harness = {_toml_string(config.default_harness)}"]
    if config.judge_harness:
        lines.append(f"judge_harness = {_toml_string(config.judge_harness)}")
    lines.extend(["", "[tracking]", f"backend = {_toml_string(config.tracking_backend)}"])
    for name, profile in config.harnesses.items():
        lines.extend(["", f"[harnesses.{name}]", "command = [" + ", ".join(_toml_string(item) for item in profile.command) + "]", f"model = {_toml_string(profile.model)}", f"timeout = {profile.timeout}", f"network = {str(profile.network).lower()}", f"guix = {str(profile.guix).lower()}"])
        if profile.allowed_env:
            lines.append("allowed_env = [" + ", ".join(_toml_string(item) for item in profile.allowed_env) + "]")
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def init_config(
    skill_root: str | Path,
    *,
    force: bool = False,
    command: tuple[str, ...] | None = None,
    codex_model: str | None = None,
    tracking_backend: str = "local",
) -> Path:
    """Create Stika's directories and a usable fixture profile.

    Harness commands are the console scripts installed with Stika
    (``stika-harness-fixture``, ``stika-harness-codex``), so the configuration
    contains no interpreter or absolute paths.

    Existing configuration is preserved unless ``force`` is explicitly set.
    No Git repository or branch is created by this function.
    """

    root = Path(skill_root)
    if not root.is_dir():
        raise ConfigError(f"Skill root does not exist: {root}")
    target = root / CONFIG_DIR / CONFIG_FILE
    if target.exists() and not force:
        raise ConfigError(f"Stika configuration already exists: {target}")
    if tracking_backend not in TRACKING_BACKENDS:
        raise ConfigError(f"tracking backend must be one of: {', '.join(TRACKING_BACKENDS)}")
    if command is None:
        command = FIXTURE_HARNESS_COMMAND
    harnesses = {
        "fixture": HarnessProfile(
            command=command,
            model="fixture",
            timeout=600,
            network=False,
            allowed_env=(),
            guix=False,
        )
    }
    default_harness = "fixture"
    if codex_model:
        harnesses["codex"] = HarnessProfile(
            command=(*CODEX_HARNESS_COMMAND, "--model", codex_model),
            model=codex_model,
            timeout=900,
            network=True,
            allowed_env=("CODEX_HOME", "HOME"),
            guix=False,
        )
        default_harness = "codex"
    config = StikaConfig(
        version=1,
        skill_path=".",
        harnesses=harnesses,
        default_harness=default_harness,
        judge_harness="codex" if codex_model else None,
        tracking_backend=tracking_backend,
    )
    target = write_config(target, config)
    for directory in (target.parent / "guix", target.parent / "evals", target.parent / "scorecards"):
        directory.mkdir(parents=True, exist_ok=True)
    initialize_guix_files(root, force=force)
    return target


def initialize_guix_files(skill_root: str | Path, *, force: bool = False) -> tuple[Path, Path]:
    """Write a minimal manifest and snapshot the user's current Guix channels."""

    guix_dir = Path(skill_root) / CONFIG_DIR / "guix"
    guix_dir.mkdir(parents=True, exist_ok=True)
    channels = guix_dir / "channels.scm"
    manifest = guix_dir / "manifest.scm"
    if force or not manifest.exists():
        manifest.write_text('(specifications->manifest (list "python" "git"))\n', encoding="utf-8")
    if force or not channels.exists():
        if shutil.which("guix"):
            described = run_command(["guix", "describe", "-f", "channels"])
            channels.write_text(described.stdout, encoding="utf-8")
        else:
            channels.write_text(
                "; Replace this file with: guix describe -f channels > .stika/guix/channels.scm\n"
                "(list (channel (name 'guix) (url \"https://git.savannah.gnu.org/git/guix.git\") (branch \"master\")))\n",
                encoding="utf-8",
            )
    return channels, manifest
