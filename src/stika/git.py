"""Small, conservative Git helpers used for Stika hypothesis branches."""

from __future__ import annotations

import re
from pathlib import Path

from .errors import CommandError, ValidationError
from .util import run_command


def is_git_repository(path: str | Path) -> bool:
    result = run_command(["git", "-C", str(Path(path)), "rev-parse", "--show-toplevel"], check=False)
    return result.returncode == 0


def worktree_status(path: str | Path) -> tuple[str, ...]:
    root = Path(path)
    result = run_command(["git", "-C", str(root), "status", "--porcelain=v1"], check=True)
    return tuple(line for line in result.stdout.splitlines() if line)


def ensure_clean(path: str | Path) -> None:
    if worktree_status(path):
        raise ValidationError(f"Git worktree is dirty: {path}; commit or clean changes before starting a hypothesis")


def current_revision(path: str | Path) -> str:
    result = run_command(["git", "-C", str(Path(path)), "rev-parse", "HEAD"])
    return result.stdout.strip()


def current_branch(path: str | Path) -> str | None:
    """Return the checked-out branch name, or None when HEAD is detached."""

    result = run_command(["git", "-C", str(Path(path)), "branch", "--show-current"])
    return result.stdout.strip() or None


def sanitize_branch_part(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip(".-")
    if not value:
        raise ValidationError("Branch name component cannot be empty")
    return value


def hypothesis_branch(skill: str, hypothesis: str) -> str:
    return f"stika/{sanitize_branch_part(skill)}/{sanitize_branch_part(hypothesis)}"


def create_hypothesis_branch(path: str | Path, *, skill: str, hypothesis: str, base: str | None = None) -> str:
    """Create and check out a hypothesis branch after a clean-worktree check."""

    root = Path(path)
    if not is_git_repository(root):
        raise ValidationError(f"Not a Git repository: {root}")
    ensure_clean(root)
    branch = hypothesis_branch(skill, hypothesis)
    args = ["git", "-C", str(root), "switch", "-c", branch]
    if base:
        args.extend([base])
    try:
        run_command(args)
    except CommandError as exc:
        raise ValidationError(f"Unable to create hypothesis branch {branch}: {exc}") from exc
    return branch


__all__ = [
    "create_hypothesis_branch",
    "current_branch",
    "current_revision",
    "ensure_clean",
    "hypothesis_branch",
    "is_git_repository",
    "sanitize_branch_part",
    "worktree_status",
]
