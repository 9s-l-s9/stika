from pathlib import Path
import subprocess

import pytest

from stika.channels import ChannelStore, find_skill, install_skill, load_channel, search_channel
from stika.errors import ValidationError
from stika.models import ChannelSkill


def write_manifest(path: Path, text: str) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    file = path / "channel.toml"
    file.write_text(text, encoding="utf-8")
    return file


def test_load_channel_and_search(tmp_path: Path) -> None:
    file = write_manifest(
        tmp_path,
        """version = 1
name = "demo"
source = "https://example.test/channel.git"
revision = "abc123"

[[skills]]
id = "writer"
git = "https://example.test/writer.git"
revision = "dddddddddddddddddddddddddddddddddddddddd"
description = "Writes concise prose"
""",
    )
    channel = load_channel(file)
    assert find_skill(channel, "writer").revision == "d" * 40
    assert [item.id for item in search_channel(channel, "prose")] == ["writer"]


def test_duplicate_channel_ids_are_rejected(tmp_path: Path) -> None:
    file = write_manifest(
        tmp_path,
        """name = "demo"
[[skills]]
id = "same"
git = "https://example.test/a.git"
revision = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
[[skills]]
id = "same"
git = "https://example.test/b.git"
revision = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
""",
    )
    with pytest.raises(ValidationError, match="duplicate"):
        load_channel(file)


def test_subdirectory_cannot_escape_repository(tmp_path: Path) -> None:
    file = write_manifest(
        tmp_path,
        """name = "demo"
[[skills]]
id = "bad"
git = "https://example.test/a.git"
revision = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
subdirectory = "../outside"
""",
    )
    with pytest.raises(ValidationError, match="within"):
        load_channel(file)


def test_channel_store_preserves_external_source(tmp_path: Path) -> None:
    source = tmp_path / "source"
    write_manifest(source, 'name = "demo"\n')
    store = ChannelStore(tmp_path / "store")
    store.add("demo", source)
    assert store.get("demo").source == str(source)


def test_channel_rejects_moving_revision(tmp_path: Path) -> None:
    file = write_manifest(
        tmp_path,
        'name = "demo"\n[[skills]]\nid = "writer"\ngit = "https://example.test/writer.git"\nrevision = "main"\n',
    )
    with pytest.raises(ValidationError, match="exact"):
        load_channel(file)


def test_install_checks_out_exact_nested_skill_revision(tmp_path: Path) -> None:
    source = tmp_path / "source"
    skill = source / "skills" / "writer"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: writer\ndescription: Writes text.\n---\n")
    subprocess.run(["git", "init", str(source)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(source), "config", "user.name", "Tests"], check=True)
    subprocess.run(["git", "-C", str(source), "config", "user.email", "tests@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(source), "add", "."], check=True)
    subprocess.run(["git", "-C", str(source), "commit", "-m", "skill"], check=True, capture_output=True)
    revision = subprocess.run(
        ["git", "-C", str(source), "rev-parse", "HEAD"], check=True, text=True, capture_output=True
    ).stdout.strip()
    installed = install_skill(ChannelSkill("writer", str(source), revision, "skills/writer"), tmp_path / "installed")
    assert installed.name == "writer"
    actual = subprocess.run(
        ["git", "-C", str(tmp_path / "installed"), "rev-parse", "HEAD"], check=True, text=True, capture_output=True
    ).stdout.strip()
    assert actual == revision
