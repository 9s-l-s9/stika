"""Versioned channel manifests and pinned skill installation."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import tomllib
try:
    import yaml
except ModuleNotFoundError:  # pragma: no cover - optional dependency fallback
    yaml = None  # type: ignore[assignment]

from .errors import CommandError, ValidationError
from .models import Channel, ChannelSkill
from .util import run_command


_COMMIT = re.compile(r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")


def _manifest_path(path: Path) -> Path:
    if path.is_file():
        return path
    for name in ("channel.toml", "channel.yaml", "channel.yml", "channel.json", "manifest.toml", "manifest.yaml", "manifest.yml", "manifest.json"):
        candidate = path / name
        if candidate.is_file():
            return candidate
    raise ValidationError(f"No channel manifest found in {path}")


def _entry(data: Any, *, source: Path) -> ChannelSkill:
    if not isinstance(data, dict):
        raise ValidationError(f"{source}: each skill entry must be a table")
    identifier = data.get("id", data.get("name"))
    git = data.get("git", data.get("url"))
    revision = data.get("revision", data.get("rev"))
    if not all(isinstance(value, str) and value.strip() for value in (identifier, git, revision)):
        raise ValidationError(f"{source}: skill entries require non-empty id, git, and revision")
    if not _COMMIT.fullmatch(revision):
        raise ValidationError(f"{source}: skill revision must be an exact 40- or 64-character Git commit")
    subdirectory = data.get("subdirectory", data.get("path", "."))
    description = data.get("description", "")
    if not isinstance(subdirectory, str) or not isinstance(description, str):
        raise ValidationError(f"{source}: subdirectory and description must be strings")
    if Path(subdirectory).is_absolute() or ".." in Path(subdirectory).parts:
        raise ValidationError(f"{source}: subdirectory must stay within the repository")
    return ChannelSkill(id=identifier, git=git, revision=revision, subdirectory=subdirectory or ".", description=description)


def _raw_manifest(file: Path) -> dict[str, Any]:
    try:
        text = file.read_text(encoding="utf-8")
        if file.suffix == ".toml":
            data = tomllib.loads(text)
        elif file.suffix in {".yaml", ".yml"}:
            if yaml is None:
                raise ValidationError("PyYAML is required to read YAML channel manifests")
            data = yaml.safe_load(text)
        elif file.suffix == ".json":
            data = json.loads(text)
        else:
            raise ValidationError(f"Unsupported channel manifest format: {file}")
    except (OSError, ValueError, ValidationError, tomllib.TOMLDecodeError) as exc:
        raise ValidationError(f"Invalid channel manifest {file}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValidationError(f"{file}: channel manifest must be a table")
    return data


def load_channel(path: str | Path) -> Channel:
    file = _manifest_path(Path(path))
    data = _raw_manifest(file)
    version = data.get("version", 1)
    if version != 1:
        raise ValidationError(f"{file}: unsupported channel version {version}")
    name = data.get("name", file.parent.name)
    source = data.get("source", str(file.parent))
    revision = data.get("revision")
    skills_data = data.get("skills", [])
    if isinstance(skills_data, dict):
        skills_data = [dict(value, id=identifier) if isinstance(value, dict) else value for identifier, value in skills_data.items()]
    if not isinstance(name, str) or not name:
        raise ValidationError(f"{file}: name must be a non-empty string")
    if not isinstance(source, str) or not isinstance(revision, (str, type(None))):
        raise ValidationError(f"{file}: source and revision must be strings")
    if not isinstance(skills_data, list):
        raise ValidationError(f"{file}: skills must be a list or table")
    skills = tuple(_entry(item, source=file) for item in skills_data)
    identifiers = [skill.id for skill in skills]
    if len(set(identifiers)) != len(identifiers):
        duplicates = sorted({item for item in identifiers if identifiers.count(item) > 1})
        raise ValidationError(f"{file}: duplicate skill id(s): {', '.join(duplicates)}")
    return Channel(name=name, source=source, revision=revision, skills=skills)


def validate_channel(channel: Channel) -> Channel:
    identifiers = [entry.id for entry in channel.skills]
    if len(identifiers) != len(set(identifiers)):
        raise ValidationError("channel contains duplicate skill IDs")
    for entry in channel.skills:
        _entry(entry.__dict__, source=Path(channel.source))
    return channel


def search_channel(channel: Channel, query: str) -> tuple[ChannelSkill, ...]:
    needle = query.casefold()
    return tuple(skill for skill in channel.skills if needle in skill.id.casefold() or needle in skill.description.casefold())


def find_skill(channel: Channel, identifier: str) -> ChannelSkill:
    for skill in channel.skills:
        if skill.id == identifier:
            return skill
    raise ValidationError(f"Skill '{identifier}' is not present in channel '{channel.name}'")


def install_skill(entry: ChannelSkill, destination: str | Path, *, force: bool = False) -> Path:
    """Clone a pinned skill repository and return its skill root.

    Installation never overwrites a non-empty destination.  ``force`` only
    permits an empty existing directory; it does not delete user data.
    """

    target = Path(destination)
    if target.exists():
        if not target.is_dir() or any(target.iterdir()):
            raise CommandError(f"Install destination is not empty: {target}")
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
    run_command(["git", "clone", entry.git, str(target)])
    try:
        run_command(["git", "-C", str(target), "checkout", "--detach", entry.revision])
    except CommandError:
        # A failed clone leaves a recoverable directory; make the reason clear.
        raise
    skill_root = target / entry.subdirectory
    if not skill_root.is_dir():
        raise ValidationError(f"Installed skill subdirectory does not exist: {skill_root}")
    return skill_root


class ChannelStore:
    """A small local channel registry suitable for the CLI and tests."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, name: str) -> Path:
        if not name or Path(name).name != name:
            raise ValidationError(f"Invalid channel name: {name}")
        return self.root / name

    def add(self, name: str, source: str | Path) -> Channel:
        target = self._path(name)
        if target.exists():
            raise ValidationError(f"Channel already exists: {name}")
        source_path = Path(source)
        if source_path.exists():
            channel = load_channel(source_path)
            target.mkdir()
            shutil.copy2(_manifest_path(source_path), target / _manifest_path(source_path).name)
        else:
            with tempfile.TemporaryDirectory(prefix="stika-channel-") as temporary:
                run_command(["git", "clone", source, temporary])
                channel = load_channel(temporary)
                target.mkdir()
                shutil.copy2(_manifest_path(Path(temporary)), target / "channel.toml")
        (target / ".source").write_text(str(source), encoding="utf-8")
        return replace(channel, source=str(source))

    def get(self, name: str) -> Channel:
        target = self._path(name)
        channel = load_channel(target)
        source_file = target / ".source"
        return replace(channel, source=source_file.read_text(encoding="utf-8")) if source_file.is_file() else channel

    def list(self) -> tuple[Channel, ...]:
        return tuple(self.get(path.name) for path in sorted(self.root.iterdir()) if path.is_dir())

    def update(self, name: str) -> Channel:
        # Manifests are immutable snapshots in the local store.  Refreshing a
        # source replaces only that snapshot after successfully reading it.
        current = self.get(name)
        source = current.source
        target = self._path(name)
        source_path = Path(source)
        if source_path.exists():
            refreshed = load_channel(source_path)
            manifest = _manifest_path(source_path)
            shutil.copy2(manifest, target / manifest.name)
        else:
            with tempfile.TemporaryDirectory(prefix="stika-channel-") as temporary:
                run_command(["git", "clone", source, temporary])
                refreshed = load_channel(temporary)
                manifest = _manifest_path(Path(temporary))
                shutil.copy2(manifest, target / manifest.name)
        (target / ".source").write_text(source, encoding="utf-8")
        return replace(refreshed, source=source)


__all__ = ["ChannelStore", "find_skill", "install_skill", "load_channel", "search_channel", "validate_channel"]
