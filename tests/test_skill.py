from pathlib import Path

import pytest

from stika.errors import ValidationError
from stika.skill import parse_skill, validate_skill


def write_skill(root: Path, front_matter: str = "name: demo-skill\ndescription: A useful demo") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    file = root / "SKILL.md"
    file.write_text(f"---\n{front_matter}\n---\n\n# Demo\n", encoding="utf-8")
    return file


def test_parse_skill_metadata_and_body(tmp_path: Path) -> None:
    write_skill(tmp_path, "name: demo-skill\ndescription: A useful demo\nmetadata:\n  team: tools\nallowed-tools: Read Write")
    document = parse_skill(tmp_path)
    assert document.metadata.name == "demo-skill"
    assert document.metadata.metadata == {"team": "tools"}
    assert document.metadata.allowed_tools == "Read Write"
    assert "# Demo" in document.body


def test_invalid_skill_reports_actionable_error(tmp_path: Path) -> None:
    write_skill(tmp_path, "name: Bad Name\ndescription: A useful demo")
    with pytest.raises(ValidationError, match="lowercase"):
        validate_skill(tmp_path, use_reference_validator=False)


def test_missing_front_matter_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "SKILL.md").write_text("# no metadata\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="front matter"):
        parse_skill(tmp_path)
