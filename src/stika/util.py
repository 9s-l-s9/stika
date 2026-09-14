from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any, Iterable

from .errors import CommandError


def run_command(
    args: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
    input_text: str | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            args,
            cwd=cwd,
            env=env,
            input=input_text,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise CommandError(f"Command not found: {args[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise CommandError(f"Command timed out after {timeout}s: {args[0]}") from exc
    if check and result.returncode:
        detail = result.stderr.strip() or result.stdout.strip() or "no output"
        raise CommandError(f"Command failed ({result.returncode}): {' '.join(args)}\n{detail}")
    return result


def stable_json(value: Any, *, indent: int | None = None) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":") if indent is None else None, indent=indent)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_files(paths: Iterable[Path], root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(paths):
        relative = path.relative_to(root).as_posix()
        digest.update(relative.encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def xdg_config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))



SOURCE_DIGEST_EXCLUDES: tuple[str, ...] = (".git", ".stika/scorecards", ".stika/experiments.tsv")


def source_digest(skill_root: str | Path) -> str:
    """Digest of all skill files, excluding Git data, scorecards and the experiment log."""

    root = Path(skill_root).resolve()
    excluded = tuple((root / rel).resolve() for rel in SOURCE_DIGEST_EXCLUDES)
    files = []
    for path in root.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        if any(path == ex or ex in path.parents for ex in excluded):
            continue
        files.append(path)
    return sha256_files(files, root)
