from pathlib import Path

import pytest

from stika.errors import ValidationError
from stika.git import create_hypothesis_branch, current_branch, hypothesis_branch, worktree_status
from stika.util import run_command


def git_repo(path: Path) -> None:
    run_command(["git", "init", "-q", str(path)])
    run_command(["git", "-C", str(path), "config", "user.email", "test@example.test"])
    run_command(["git", "-C", str(path), "config", "user.name", "Test"])
    (path / "SKILL.md").write_text("---\nname: demo\ndescription: demo\n---\n", encoding="utf-8")
    run_command(["git", "-C", str(path), "add", "."])
    run_command(["git", "-C", str(path), "commit", "-qm", "initial"])


def test_hypothesis_branch_is_stable_and_sanitized() -> None:
    assert hypothesis_branch("my skill", "try / concise") == "stika/my-skill/try-concise"


def test_create_hypothesis_branch_refuses_dirty_worktree(tmp_path: Path) -> None:
    git_repo(tmp_path)
    (tmp_path / "notes.txt").write_text("uncommitted", encoding="utf-8")
    assert worktree_status(tmp_path)
    with pytest.raises(ValidationError, match="dirty"):
        create_hypothesis_branch(tmp_path, skill="demo", hypothesis="test")


def test_create_hypothesis_branch_creates_branch_without_editing_base(tmp_path: Path) -> None:
    git_repo(tmp_path)
    branch = create_hypothesis_branch(tmp_path, skill="demo", hypothesis="test")
    assert branch == "stika/demo/test"
    assert current_branch(tmp_path) == branch
    assert not worktree_status(tmp_path)
