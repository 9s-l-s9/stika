from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal


# How a case-repetition ended.  ``ok`` and ``run_failed`` are statements about
# the task; ``grader_failed`` is a statement about the measurement.  Keeping
# them apart is what stops a missing executable from looking like a bad skill.
CaseStatus = Literal["ok", "run_failed", "grader_failed"]


@dataclass(frozen=True)
class SkillMetadata:
    name: str
    description: str
    license: str | None = None
    compatibility: str | None = None
    metadata: dict[str, str] = field(default_factory=dict)
    allowed_tools: str | None = None


@dataclass(frozen=True)
class ChannelSkill:
    id: str
    git: str
    revision: str
    subdirectory: str = "."
    description: str = ""


@dataclass(frozen=True)
class Channel:
    name: str
    source: str
    revision: str | None
    skills: tuple[ChannelSkill, ...]


@dataclass(frozen=True)
class HarnessProfile:
    command: tuple[str, ...]
    model: str = ""
    timeout: int = 600
    network: bool = True
    allowed_env: tuple[str, ...] = ()
    guix: bool = True


@dataclass(frozen=True)
class StikaConfig:
    version: int
    skill_path: str
    harnesses: dict[str, HarnessProfile]
    default_harness: str
    judge_harness: str | None = None
    tracking_backend: str = "local"


@dataclass(frozen=True)
class HarnessRequest:
    schema_version: int
    run_id: str
    role: Literal["candidate", "judge"]
    skill_root: str
    prompt: str
    model: str
    metadata: dict[str, Any] = field(default_factory=dict)
    workspace: str | None = None
    artifacts: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["artifacts"] = list(self.artifacts)
        return payload


@dataclass
class HarnessResult:
    output: str
    metrics: dict[str, float] = field(default_factory=dict)
    artifacts: list[dict[str, str]] = field(default_factory=list)
    traces: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class EvalCase:
    id: str
    prompt: str
    graders: tuple[dict[str, Any], ...]
    repetitions: int = 1
    # Read-only task inputs copied into a fresh workspace before the agent runs.
    fixtures: str | None = None
    # Files the agent is expected to produce, relative to the workspace.
    artifacts: tuple[str, ...] = ()


@dataclass(frozen=True)
class EvalSuite:
    id: str
    cases: tuple[EvalCase, ...]
    primary_metric: str
    direction: Literal["higher", "lower"] = "higher"
    gates: tuple[dict[str, Any], ...] = ()


@dataclass
class CaseResult:
    case_id: str
    repetition: int
    output: str
    scores: dict[str, float]
    run_id: str
    error: str | None = None
    usage: dict[str, float] = field(default_factory=dict)
    latency_seconds: float | None = None
    status: CaseStatus = "ok"
    produced_artifacts: tuple[str, ...] = ()
    missing_artifacts: tuple[str, ...] = ()
    evidence: str | None = None

    @property
    def measured(self) -> bool:
        """True when this case-repetition produced a usable score."""

        return self.status != "grader_failed"


def path_value(value: str, base: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else base / path
