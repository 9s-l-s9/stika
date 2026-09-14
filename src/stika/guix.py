"""Construction and execution of pinned GNU Guix environments.

The rest of Stika only needs a small, declarative boundary around Guix.  This
module deliberately does not invoke a shell: commands are assembled as argv
lists and passed to :mod:`subprocess`, which keeps skill content and command
arguments separate and makes the command easy to inspect in tests.
"""

from __future__ import annotations

import os
import subprocess
import fcntl
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterator, Mapping, Sequence

from .errors import CommandError


@dataclass(frozen=True)
class GuixSpec:
    """Inputs used to execute one command in a Guix container.

    ``workspace`` is the only host path mounted read-write.  It is mounted at
    ``container_workspace`` so a harness can write artifacts without being able
    to see the rest of the host filesystem.  ``exposed`` adds read-only mounts:
    an experiment gives the agent a writable task workspace and exposes the
    skill source beside it, so the skill under evaluation cannot be edited by
    the run that is measuring it.
    """

    workspace: Path
    command: tuple[str, ...]
    channels: Path | None = None
    manifest: Path | None = None
    network: bool = False
    allowed_env: tuple[str, ...] = ()
    container_workspace: str = "/workspace"
    exposed: tuple[tuple[str, str], ...] = ()
    guix: str = "guix"
    # Guix defines zero jobs as no local builds. Binary substitutes can still
    # be downloaded, but missing substitutes fail instead of compiling source.
    max_jobs: int = 0
    cores: int = 1

    def __post_init__(self) -> None:
        if not self.command:
            raise ValueError("GuixSpec.command must not be empty")
        if not self.container_workspace.startswith("/"):
            raise ValueError("container_workspace must be an absolute path")
        if any(not name or "=" in name for name in self.allowed_env):
            raise ValueError("allowed_env must contain environment variable names")
        for source, target in self.exposed:
            if not source or not target.startswith("/"):
                raise ValueError("exposed mounts must map a host path to an absolute container path")
        if self.max_jobs < 0 or self.cores < 1:
            raise ValueError("max_jobs must be non-negative and cores must be positive")


@dataclass(frozen=True)
class GuixExecution:
    """Result returned by :func:`run_guix`."""

    command: tuple[str, ...]
    stdout: str
    stderr: str
    returncode: int


def build_guix_command(spec: GuixSpec) -> list[str]:
    """Return the deterministic argv for a Guix container invocation.

    ``--channels`` is intentionally attached to ``time-machine`` and
    ``--manifest`` to ``shell``.  This makes both pins visible in the command
    and avoids relying on a user's global channel configuration.
    """

    workspace = spec.workspace.expanduser().resolve()
    args: list[str] = [spec.guix]
    if spec.channels is not None:
        args.extend(
            [
                "time-machine",
                f"--channels={spec.channels.expanduser().resolve()}",
                f"--max-jobs={spec.max_jobs}",
                f"--cores={spec.cores}",
                "--no-offload",
            ]
        )
    else:
        args.extend(["shell", f"--max-jobs={spec.max_jobs}", f"--cores={spec.cores}", "--no-offload"])

    # With time-machine, the command after `--` is interpreted by the pinned
    # Guix.  Without it, we are invoking the host Guix directly.
    if spec.channels is not None:
        args.append("--")
        args.append("shell")
        args.extend([f"--max-jobs={spec.max_jobs}", f"--cores={spec.cores}", "--no-offload"])

    args.append("--container")
    if spec.network:
        args.append("--network")
    if spec.manifest is not None:
        args.append(f"--manifest={spec.manifest.expanduser().resolve()}")
    args.append(f"--share={workspace}={spec.container_workspace}")
    for source, target in spec.exposed:
        args.append(f"--expose={Path(source).expanduser().resolve()}={target}")
    for name in sorted(set(spec.allowed_env)):
        args.append(f"--preserve={name}")
    args.append("--")
    args.extend(spec.command)
    return args


def guix_lock_path() -> Path:
    """Return a per-user lock path shared by all Stika repositories."""

    # /tmp is writable both on the host and inside Stika's managed sandbox.
    # O_NOFOLLOW and the per-UID name below prevent following an attacker's
    # pre-existing symlink.
    return Path("/tmp") / f"stika-guix-{os.getuid()}.lock"


@contextmanager
def exclusive_guix_run(lock_path: Path | None = None) -> Iterator[None]:
    """Refuse concurrent Stika Guix runs to avoid duplicate heavy builds."""

    path = lock_path or guix_lock_path()
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags, 0o600)
    except OSError as exc:
        raise CommandError(f"Unable to create Guix execution lock {path}: {exc}") from exc
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise CommandError(
                "Another Stika Guix run is already active; refusing a concurrent environment build"
            ) from exc
        yield
    finally:
        os.close(descriptor)


# Short aliases are useful to callers that treat this module as a backend.
build_command = build_guix_command


def restricted_environment(
    allowed_env: Sequence[str],
    source: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return a minimal environment for launching Guix.

    Only ``PATH`` and explicitly allowed names are inherited.  ``--preserve``
    on the Guix command then forwards those names into the container.  This is
    intentionally opt-in so API keys and tracking credentials are not leaked.
    """

    source = os.environ if source is None else source
    result: dict[str, str] = {}
    if source.get("PATH"):
        result["PATH"] = source["PATH"]
    for name in allowed_env:
        if name in source:
            result[name] = source[name]
    return result


def run_guix(
    spec: GuixSpec,
    *,
    timeout: float | None = None,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> GuixExecution:
    """Execute ``spec`` and normalize command failures to ``CommandError``."""

    args = build_guix_command(spec)
    try:
        with exclusive_guix_run():
            completed = subprocess.run(
                args,
                cwd=cwd,
                env=dict(env) if env is not None else restricted_environment(spec.allowed_env),
                text=True,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
    except FileNotFoundError as exc:
        raise CommandError(f"Command not found: {args[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise CommandError(f"Command timed out after {timeout}s: {args[0]}") from exc
    if completed.returncode:
        detail = completed.stderr.strip() or completed.stdout.strip() or "no output"
        raise CommandError(f"Command failed ({completed.returncode}): {' '.join(args)}\n{detail}")
    return GuixExecution(tuple(args), completed.stdout, completed.stderr, completed.returncode)


class GuixRunner:
    """Small injectable runner useful for orchestration and tests."""

    def __init__(self, *, executable: str = "guix") -> None:
        self.executable = executable

    def command(self, spec: GuixSpec) -> list[str]:
        return build_guix_command(replace(spec, guix=self.executable))

    def run(self, spec: GuixSpec, **kwargs: object) -> GuixExecution:
        return run_guix(replace(spec, guix=self.executable), **kwargs)
