"""Read and validate skills following the Agent Skills specification.

The standard ``SKILL.md`` file consists of YAML front matter followed by a
Markdown body.  Stika deliberately keeps the parser small and returns the
standard :class:`~stika.models.SkillMetadata` object so callers do not need to
know about the YAML representation.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

try:  # PyYAML is the normal implementation; the fallback keeps inspection usable in a minimal install.
    import yaml
except ModuleNotFoundError:  # pragma: no cover - exercised only without optional runtime dependencies
    yaml = None  # type: ignore[assignment]

from .errors import ValidationError
from .models import SkillMetadata
from .util import run_command


_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_KNOWN_FIELDS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}


@dataclass(frozen=True)
class SkillDocument:
    """A parsed skill and its on-disk location."""

    root: Path
    metadata: SkillMetadata
    body: str

    @property
    def skill_file(self) -> Path:
        return self.root / "SKILL.md"


def _front_matter(contents: str, path: Path) -> tuple[Mapping[str, Any], str]:
    # The specification requires the opening delimiter to be the first line.
    lines = contents.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise ValidationError(f"{path}: SKILL.md must start with YAML front matter (---)")
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        raise ValidationError(f"{path}: YAML front matter is not closed with ---")
    raw = "".join(lines[1:end])
    try:
        if yaml is not None:
            data = yaml.safe_load(raw) or {}
        else:
            data = _minimal_yaml_mapping(raw)
    except Exception as exc:
        raise ValidationError(f"{path}: invalid YAML front matter: {exc}") from exc
    if not isinstance(data, dict):
        raise ValidationError(f"{path}: YAML front matter must be a mapping")
    return data, "".join(lines[end + 1 :])


def _minimal_yaml_mapping(raw: str) -> dict[str, Any]:
    """Parse the scalar/map subset used by standard skill front matter.

    This is intentionally not a general YAML parser.  It is only a fallback
    for installations where the declared PyYAML dependency has not yet been
    installed; nested metadata maps and quoted/scalar values are supported.
    """

    result: dict[str, Any] = {}
    current_map: dict[str, str] | None = None
    for line in raw.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if ":" not in line:
            raise ValueError(f"expected key/value line: {line!r}")
        key, value = line.strip().split(":", 1)
        key = key.strip()
        value = value.strip()
        if indent and current_map is not None:
            current_map[key] = _minimal_yaml_scalar(value)
            continue
        if not key:
            raise ValueError("empty key")
        if value:
            result[key] = _minimal_yaml_scalar(value)
            current_map = None
        else:
            current_map = {}
            result[key] = current_map
    return result


def _minimal_yaml_scalar(value: str) -> Any:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    if value in {"null", "~"}:
        return None
    if value.lower() in {"true", "false"}:
        return value.lower() == "true"
    return value


def _string_field(data: Mapping[str, Any], key: str, path: Path, *, required: bool = False) -> str | None:
    value = data.get(key)
    if value is None:
        if required:
            raise ValidationError(f"{path}: missing required field '{key}'")
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{path}: field '{key}' must be a non-empty string")
    return value


def parse_skill_metadata(data: Mapping[str, Any], *, source: Path = Path("SKILL.md")) -> SkillMetadata:
    """Validate front matter and convert it into :class:`SkillMetadata`."""

    unknown = sorted(set(data) - _KNOWN_FIELDS)
    if unknown:
        raise ValidationError(f"{source}: unsupported front matter field(s): {', '.join(unknown)}")
    name = _string_field(data, "name", source, required=True)
    assert name is not None
    if len(name) > 64 or not _NAME.fullmatch(name):
        raise ValidationError(f"{source}: name must be 1-64 lowercase letters, numbers, and single hyphens")
    description = _string_field(data, "description", source, required=True)
    assert description is not None
    if len(description) > 1024:
        raise ValidationError(f"{source}: description must be at most 1024 characters")
    license_name = _string_field(data, "license", source)
    compatibility = _string_field(data, "compatibility", source)
    if compatibility is not None and len(compatibility) > 500:
        raise ValidationError(f"{source}: compatibility must be at most 500 characters")
    allowed_tools = _string_field(data, "allowed-tools", source)

    metadata = data.get("metadata", {})
    if metadata is None:
        metadata = {}
    if not isinstance(metadata, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in metadata.items()):
        raise ValidationError(f"{source}: metadata must be a mapping of string keys to string values")
    return SkillMetadata(
        name=name,
        description=description,
        license=license_name,
        compatibility=compatibility,
        metadata=dict(metadata),
        allowed_tools=allowed_tools,
    )


def parse_skill(path: str | Path) -> SkillDocument:
    """Parse ``SKILL.md`` from a skill root or a direct file path."""

    supplied = Path(path)
    skill_file = supplied if supplied.is_file() else supplied / "SKILL.md"
    if not skill_file.is_file():
        raise ValidationError(f"Skill file not found: {skill_file}")
    try:
        contents = skill_file.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValidationError(f"Unable to read {skill_file}: {exc}") from exc
    data, body = _front_matter(contents, skill_file)
    return SkillDocument(skill_file.parent, parse_skill_metadata(data, source=skill_file), body)


def inspect_skill(path: str | Path) -> SkillDocument:
    """Alias used by the CLI-facing inspection command."""

    return parse_skill(path)


def validate_skill(path: str | Path, *, use_reference_validator: bool = True) -> SkillMetadata:
    """Validate a skill and optionally run the official ``skills-ref`` tool.

    The local parser is always authoritative for actionable diagnostics.  If
    ``skills-ref`` is not installed, validation still succeeds locally; this
    keeps Stika usable in minimal environments.
    """

    document = parse_skill(path)
    if use_reference_validator and shutil.which("skills-ref"):
        result = run_command(["skills-ref", "validate", str(document.root)], check=False)
        if result.returncode:
            detail = result.stderr.strip() or result.stdout.strip() or "reference validator rejected the skill"
            raise ValidationError(f"{document.skill_file}: skills-ref validation failed: {detail}")
    return document.metadata


def find_skills(root: str | Path) -> tuple[SkillDocument, ...]:
    """Find valid-looking ``SKILL.md`` files below *root* in stable order."""

    base = Path(root)
    documents: list[SkillDocument] = []
    for skill_file in sorted(base.rglob("SKILL.md")):
        documents.append(parse_skill(skill_file))
    return tuple(documents)
