"""Hypothesis records and the append-only experiment log (ADR-003)."""

from __future__ import annotations

import tomllib
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .errors import ValidationError
from .evaluation import has_comparable_delta
from .git import current_branch, sanitize_branch_part

HYPOTHESES_DIR = ".stika/hypotheses"
EXPERIMENT_LOG = ".stika/experiments.tsv"
RESULTS: tuple[str, ...] = ("kept", "discarded", "inconclusive")
EXPERIMENT_COLUMNS: tuple[str, ...] = (
    "timestamp",
    "hypothesis",
    "branch",
    "suite",
    "primary_metric",
    "direction",
    "baseline",
    "candidate",
    "delta",
    "cost",
    "tokens",
    "latency_seconds",
    "crash_rate",
    "invalid_rate",
    "result",
    "baseline_commit",
    "candidate_commit",
    "suite_digest",
    "harness",
    "model",
    "scorecard",
    "statement",
)
EXPERIMENT_HEADER = "\t".join(EXPERIMENT_COLUMNS)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _toml_string(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
    return f'"{escaped}"'


# --------------------------------------------------------------------------- hypotheses


@dataclass(frozen=True)
class HypothesisRecord:
    slug: str
    statement: str
    branch: str
    base_branch: str
    base_revision: str
    created_at: str = field(default_factory=_now)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def hypothesis_path(root: str | Path, slug: str) -> Path:
    return Path(root) / HYPOTHESES_DIR / f"{sanitize_branch_part(slug)}.toml"


def write_hypothesis(root: str | Path, rec: HypothesisRecord) -> Path:
    if not rec.statement.strip():
        raise ValidationError("Hypothesis statement cannot be empty")
    if "\n" in rec.statement.strip():
        raise ValidationError("Hypothesis statement must be a single line")
    target = hypothesis_path(root, rec.slug)
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{f.name} = {_toml_string(str(getattr(rec, f.name)))}" for f in fields(HypothesisRecord)]
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def read_hypothesis(root: str | Path, slug: str) -> HypothesisRecord:
    target = hypothesis_path(root, slug)
    if not target.is_file():
        raise ValidationError(f"No hypothesis record for {slug!r} at {target}")
    try:
        data = tomllib.loads(target.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValidationError(f"Invalid hypothesis record {target}: {exc}") from exc
    kwargs: dict[str, str] = {}
    for f in fields(HypothesisRecord):
        value = data.get(f.name)
        if value is None and f.name == "created_at":
            continue
        if not isinstance(value, str):
            raise ValidationError(f"Hypothesis record {target} is missing string field {f.name!r}")
        kwargs[f.name] = value
    return HypothesisRecord(**kwargs)


def hypothesis_slug_from_branch(branch: str | None) -> str | None:
    """Return ``<slug>`` from ``stika/<skill>/<slug>``, or None for other branches."""

    if not branch:
        return None
    parts = branch.split("/")
    if len(parts) != 3 or parts[0] != "stika" or not parts[1] or not parts[2]:
        return None
    return parts[2]


def current_hypothesis(root: str | Path) -> HypothesisRecord:
    branch = current_branch(root)
    slug = hypothesis_slug_from_branch(branch)
    if slug is None:
        raise ValidationError(
            f"Not on a hypothesis branch (stika/<skill>/<slug>): {branch or 'detached HEAD'}; run `stika hypothesis` first"
        )
    rec = read_hypothesis(root, slug)
    return rec


# --------------------------------------------------------------------------- experiment log


@dataclass(frozen=True)
class ExperimentRow:
    timestamp: str
    hypothesis: str
    branch: str
    suite: str
    primary_metric: str
    direction: str
    baseline: str
    candidate: str
    delta: str
    cost: str
    tokens: str
    latency_seconds: str
    crash_rate: str
    invalid_rate: str
    result: str
    baseline_commit: str
    candidate_commit: str
    suite_digest: str
    harness: str
    model: str
    scorecard: str
    statement: str

    def as_dict(self) -> dict[str, str]:
        return asdict(self)

    def values(self) -> tuple[str, ...]:
        return tuple(getattr(self, name) for name in EXPERIMENT_COLUMNS)


def _clean(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        text = f"{value:.6g}"
    else:
        text = str(value)
    return text.replace("\t", " ").replace("\r", " ").replace("\n", " ")


def experiment_log_path(root: str | Path) -> Path:
    return Path(root) / EXPERIMENT_LOG


def append_experiment(root: str | Path, row: ExperimentRow) -> Path:
    if row.result not in RESULTS:
        raise ValidationError(f"Experiment result must be one of {', '.join(RESULTS)}: {row.result!r}")
    target = experiment_log_path(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    line = "\t".join(_clean(v) for v in row.values()) + "\n"
    if not target.exists() or target.stat().st_size == 0:
        target.write_text(EXPERIMENT_HEADER + "\n" + line, encoding="utf-8")
    else:
        with target.open("a", encoding="utf-8") as handle:
            handle.write(line)
    return target


def read_experiments(root: str | Path) -> list[ExperimentRow]:
    target = experiment_log_path(root)
    if not target.is_file():
        return []
    lines = target.read_text(encoding="utf-8").splitlines()
    if not lines:
        return []
    header = lines[0].split("\t")
    if header != list(EXPERIMENT_COLUMNS):
        raise ValidationError(f"Unexpected experiment log header in {target}")
    rows: list[ExperimentRow] = []
    for number, line in enumerate(lines[1:], start=2):
        if not line.strip():
            continue
        cells = line.split("\t")
        if len(cells) != len(EXPERIMENT_COLUMNS):
            raise ValidationError(f"{target}:{number}: expected {len(EXPERIMENT_COLUMNS)} columns, found {len(cells)}")
        rows.append(ExperimentRow(**dict(zip(EXPERIMENT_COLUMNS, cells))))
    return rows


_TABLE_COLUMNS: tuple[str, ...] = (
    "timestamp",
    "hypothesis",
    "suite",
    "primary_metric",
    "baseline",
    "candidate",
    "delta",
    "cost",
    "crash_rate",
    "invalid_rate",
    "result",
    "candidate_commit",
    "statement",
)


def format_experiments(rows: list[ExperimentRow] | tuple[ExperimentRow, ...], *, columns: tuple[str, ...] = _TABLE_COLUMNS) -> str:
    """Render rows as an aligned, human-readable table (for ``stika log``)."""

    table = [list(columns)] + [[getattr(r, c) for c in columns] for r in rows]
    widths = [max(len(line[i]) for line in table) for i in range(len(columns))]
    out = []
    for line in table:
        out.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(line)).rstrip())
    return "\n".join(out)


def row_from_scorecard(scorecard: Mapping[str, Any], result: str, scorecard_relpath: str | Path) -> ExperimentRow:
    """Build a log row from a scorecard."""

    if result not in RESULTS:
        raise ValidationError(f"Experiment result must be one of {', '.join(RESULTS)}: {result!r}")
    primary_metric = scorecard.get("primary_metric") or {}
    primary = scorecard.get("primary") or {}
    metrics = scorecard.get("metrics") or {}
    candidate = metrics.get("candidate") or {}
    prov = scorecard.get("provenance") or {}
    return ExperimentRow(
        timestamp=_clean(prov.get("timestamp") or _now()),
        hypothesis=_clean(prov.get("hypothesis")),
        branch=_clean(prov.get("branch")),
        suite=_clean(scorecard.get("suite_id")),
        primary_metric=_clean(primary_metric.get("name")),
        direction=_clean(primary_metric.get("direction")),
        baseline=_clean(primary.get("baseline")),
        candidate=_clean(primary.get("candidate")),
        delta=_clean(primary.get("delta")) if has_comparable_delta(scorecard) else "",
        cost=_clean(candidate.get("cost")),
        tokens=_clean(candidate.get("tokens")),
        latency_seconds=_clean(candidate.get("latency_seconds")),
        crash_rate=_clean(candidate.get("crash_rate")),
        invalid_rate=_clean(candidate.get("invalid_rate")),
        result=result,
        baseline_commit=_clean(prov.get("baseline_commit")),
        candidate_commit=_clean(prov.get("candidate_commit")),
        suite_digest=_clean(scorecard.get("suite_digest")),
        harness=_clean(prov.get("harness")),
        model=_clean(prov.get("model")),
        scorecard=_clean(Path(scorecard_relpath).as_posix()),
        statement=_clean(prov.get("statement")),
    )


__all__ = [
    "EXPERIMENT_COLUMNS",
    "EXPERIMENT_HEADER",
    "EXPERIMENT_LOG",
    "HYPOTHESES_DIR",
    "RESULTS",
    "ExperimentRow",
    "HypothesisRecord",
    "append_experiment",
    "current_hypothesis",
    "experiment_log_path",
    "format_experiments",
    "hypothesis_path",
    "hypothesis_slug_from_branch",
    "read_experiments",
    "read_hypothesis",
    "row_from_scorecard",
    "write_hypothesis",
]
