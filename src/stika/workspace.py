"""Fresh task workspaces and retained artifact evidence.

A skill's source is read-only during an experiment.  Anything the agent
produces belongs in a *task workspace*: a directory created per side, case and
repetition, seeded from the case's declared fixtures, handed to the harness as
its working directory, and thrown away once its declared artifacts have been
copied into a retention directory.

Keeping the two apart is what makes an artifact-producing experiment
trustworthy.  The agent cannot edit the skill it is being evaluated on, one
case cannot leak state into the next, and the evidence behind a score survives
the cleanup that removes the workspace itself.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from .errors import ValidationError
from .models import EvalCase


ARTIFACT_DIR = "artifacts"
RUN_FILE = "run.json"
OUTPUT_FILE = "output.txt"
STDERR_FILE = "stderr.txt"


def safe_relative(value: str, *, where: str) -> Path:
    """Validate a suite-declared path as relative and contained.

    Fixtures and artifacts are named in a versioned suite, so they are trusted
    to about the same degree as the skill itself — but a path that escapes the
    workspace would silently turn an evaluation into a write anywhere on the
    host, so it is rejected outright rather than normalized.
    """

    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{where} must be a non-empty path")
    path = Path(value)
    if path.is_absolute() or path.as_posix().startswith("~"):
        raise ValidationError(f"{where} must be a relative path, not {value!r}")
    if any(part == ".." for part in path.parts):
        raise ValidationError(f"{where} must not traverse outside the workspace: {value!r}")
    return path


@dataclass(frozen=True)
class TaskWorkspace:
    """One writable directory handed to the agent for one case-repetition."""

    root: Path
    case_id: str
    repetition: int
    side: str
    declared: tuple[str, ...] = ()
    evidence: Path | None = None
    produced: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)

    def artifact_paths(self) -> dict[str, Path]:
        return {name: self.root / safe_relative(name, where="case.artifacts") for name in self.declared}

    def collect(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Copy declared artifacts into the retention directory.

        Called immediately after the agent finishes and before grading, so the
        preserved copy is the agent's output rather than whatever a grader may
        leave behind.  Returns ``(produced, missing)`` artifact names.
        """

        produced: list[str] = []
        missing: list[str] = []
        for name, source in self.artifact_paths().items():
            if not source.exists():
                missing.append(name)
                continue
            produced.append(name)
            if self.evidence is None:
                continue
            target = self.evidence / ARTIFACT_DIR / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.is_dir():
                shutil.copytree(source, target, dirs_exist_ok=True)
            else:
                shutil.copy2(source, target)
        self.produced[:] = produced
        self.missing[:] = missing
        return tuple(produced), tuple(missing)

    def write_evidence(
        self,
        *,
        output: str,
        stderr: str = "",
        record: Mapping[str, Any] | None = None,
    ) -> Path | None:
        """Persist the raw output and a small run record next to the artifacts.

        Raw material stays in the Git-local state directory; nothing written
        here is versioned or copied into a scorecard.
        """

        if self.evidence is None:
            return None
        self.evidence.mkdir(parents=True, exist_ok=True)
        (self.evidence / OUTPUT_FILE).write_text(output, encoding="utf-8")
        if stderr:
            (self.evidence / STDERR_FILE).write_text(stderr, encoding="utf-8")
        payload: dict[str, Any] = {
            "case_id": self.case_id,
            "repetition": self.repetition,
            "side": self.side,
            "declared_artifacts": list(self.declared),
            "produced_artifacts": list(self.produced),
            "missing_artifacts": list(self.missing),
        }
        payload.update({str(k): v for k, v in dict(record or {}).items()})
        (self.evidence / RUN_FILE).write_text(json.dumps(payload, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        return self.evidence


class WorkspaceProvider:
    """Creates one fresh workspace per case-repetition for a single side.

    ``fixtures_root`` is the experiment root, not the side being evaluated:
    both sides must receive byte-identical task inputs, otherwise the
    comparison measures the fixtures rather than the skill.
    """

    def __init__(
        self,
        *,
        side: str,
        fixtures_root: Path,
        evidence_root: Path | None = None,
        base: Path | None = None,
    ) -> None:
        self.side = side
        self.fixtures_root = Path(fixtures_root).resolve()
        self.evidence_root = Path(evidence_root).resolve() if evidence_root is not None else None
        self.base = Path(base) if base is not None else None

    def fixture_source(self, case: EvalCase) -> Path | None:
        if not case.fixtures:
            return None
        relative = safe_relative(case.fixtures, where=f"case {case.id!r} fixtures")
        source = self.fixtures_root / relative
        if not source.is_dir():
            raise ValidationError(f"Case {case.id!r} declares fixtures {case.fixtures!r}, which is not a directory: {source}")
        return source

    def evidence_dir(self, case: EvalCase, repetition: int) -> Path | None:
        if self.evidence_root is None:
            return None
        return self.evidence_root / self.side / case.id / str(repetition)

    @contextmanager
    def open(self, case: EvalCase, repetition: int) -> Iterator[TaskWorkspace]:
        source = self.fixture_source(case)
        for name in case.artifacts:
            safe_relative(name, where=f"case {case.id!r} artifacts")
        parent = Path(tempfile.mkdtemp(prefix="stika-task-", dir=str(self.base) if self.base else None))
        root = parent / "workspace"
        root.mkdir()
        if source is not None:
            shutil.copytree(source, root, dirs_exist_ok=True)
        evidence = self.evidence_dir(case, repetition)
        if evidence is not None:
            evidence.mkdir(parents=True, exist_ok=True)
        try:
            yield TaskWorkspace(
                root=root,
                case_id=case.id,
                repetition=repetition,
                side=self.side,
                declared=tuple(case.artifacts),
                evidence=evidence,
            )
        finally:
            shutil.rmtree(parent, ignore_errors=True)


def list_evidence(evidence_root: str | Path) -> list[dict[str, Any]]:
    """Return the retained run records below *evidence_root*, newest last."""

    root = Path(evidence_root)
    records: list[dict[str, Any]] = []
    if not root.is_dir():
        return records
    for run_file in sorted(root.rglob(RUN_FILE)):
        try:
            payload = json.loads(run_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        payload["directory"] = str(run_file.parent)
        records.append(payload)
    return records


__all__: Sequence[str] = (
    "ARTIFACT_DIR",
    "TaskWorkspace",
    "WorkspaceProvider",
    "list_evidence",
    "safe_relative",
)
