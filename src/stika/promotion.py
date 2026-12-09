"""Advisory promotion gates and safe, scoped Git commits.

Promotion is intentionally conservative: this module can stage and commit
explicit paths after a caller has reviewed the scorecard, but it never merges,
pushes, or opens a pull request.
"""

from __future__ import annotations

import operator
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .errors import ValidationError
from .evaluation import GateResult, has_comparable_delta, suite_digest
from .util import run_command


_OPERATORS: dict[str, Callable[[float, float], bool]] = {
    ">=": operator.ge,
    ">": operator.gt,
    "=": operator.eq,
    "==": operator.eq,
    "<=": operator.le,
    "<": operator.lt,
    "!=": operator.ne,
}


@dataclass(frozen=True)
class PromotionReport:
    gates: tuple[GateResult, ...]
    overridden: bool = False
    override_reason: str | None = None

    @property
    def passed(self) -> bool:
        return all(g.passed for g in self.gates)

    @property
    def admissible(self) -> bool:
        return self.passed or self.overridden

    def as_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "admissible": self.admissible,
            "overridden": self.overridden,
            "override_reason": self.override_reason,
            "gates": [g.as_dict() for g in self.gates],
        }


def _metrics(scorecard: Mapping[str, Any], side: str = "candidate") -> Mapping[str, Any]:
    metrics = scorecard.get("metrics", scorecard)
    if isinstance(metrics, Mapping) and isinstance(metrics.get(side), Mapping):
        return metrics[side]
    return metrics if isinstance(metrics, Mapping) else {}


def _metric_value(scorecard: Mapping[str, Any], metric: str, side: str = "candidate") -> float | None:
    if side == "delta" and not has_comparable_delta(scorecard, metric):
        return None
    source = _metrics(scorecard, side)
    value: Any = source
    for part in metric.split("."):
        if not isinstance(value, Mapping) or part not in value:
            return None
        value = value[part]
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _gate_threshold(gate: Mapping[str, Any]) -> tuple[str, float]:
    op = str(gate.get("operator", gate.get("comparison", ">=")))
    threshold = gate.get("threshold", gate.get("minimum", gate.get("expected", gate.get("value"))))
    if threshold is None:
        raise ValidationError("Promotion gate requires threshold/minimum/expected")
    try:
        return op, float(threshold)
    except (TypeError, ValueError) as exc:
        raise ValidationError("Promotion gate threshold must be numeric") from exc


def evaluate_gates(
    scorecard: Mapping[str, Any],
    gates: Iterable[Mapping[str, Any]] | None = None,
    *,
    side: str = "candidate",
) -> tuple[GateResult, ...]:
    """Evaluate configured gates without making them hard blockers."""

    configured = list(gates if gates is not None else scorecard.get("gates", ()))
    results: list[GateResult] = []
    for index, raw in enumerate(configured):
        if not isinstance(raw, Mapping):
            raise ValidationError(f"Promotion gate {index} must be a mapping")
        metric = raw.get("metric", raw.get("name"))
        if not isinstance(metric, str) or not metric:
            raise ValidationError(f"Promotion gate {index} requires metric")
        op, expected = _gate_threshold(raw)
        if op not in _OPERATORS:
            raise ValidationError(f"Unsupported promotion gate operator: {op}")
        gate_side = str(raw.get("side", side))
        actual = _metric_value(scorecard, metric, gate_side)
        passed = actual is not None and _OPERATORS[op](actual, expected)
        if actual is None:
            reason = f"metric {metric!r} is missing"
        elif passed:
            reason = f"{actual:g} {op} {expected:g}"
        else:
            reason = f"{actual:g} does not satisfy {op} {expected:g}"
        results.append(GateResult(str(raw.get("id", metric)), passed, actual, expected, op, reason))
    return tuple(results)


def check_promotion(
    scorecard: Mapping[str, Any],
    gates: Iterable[Mapping[str, Any]] | None = None,
    *,
    override: bool = False,
    override_reason: str | None = None,
) -> PromotionReport:
    gate_results = evaluate_gates(scorecard, gates)
    if override and not (override_reason and override_reason.strip()):
        raise ValidationError("A reason is required when overriding promotion gates")
    return PromotionReport(gate_results, bool(override), override_reason)


def verify_scorecard_freshness(
    scorecard: Mapping[str, Any],
    *,
    suite: Any,
    candidate_source_digest: str | None,
    candidate_commit: str | None,
) -> None:
    """Refuse to conclude on a scorecard that no longer describes the candidate.

    ``suite`` is an EvalSuite or a suite digest string.  A candidate evaluated from the worktree is checked by source digest;
    one evaluated at a commit is checked by commit sha.
    """

    expected_suite = suite if isinstance(suite, str) else suite_digest(suite)
    actual_suite = scorecard.get("suite_digest")
    if actual_suite != expected_suite:
        raise ValidationError(
            f"Scorecard suite digest {actual_suite} does not match the current suite {expected_suite}; re-run `stika evaluate`"
        )
    provenance = scorecard.get("provenance")
    if not isinstance(provenance, Mapping):
        raise ValidationError(
            "Scorecard is missing candidate provenance; re-run `stika evaluate`"
        )
    if not provenance:
        raise ValidationError(
            "Scorecard is missing candidate provenance; re-run `stika evaluate`"
        )
    scored_commit = provenance.get("candidate_commit")
    scored_digest = provenance.get("candidate_source_digest")
    if not isinstance(scored_commit, str) or not scored_commit:
        raise ValidationError(
            "Scorecard is missing candidate commit provenance; re-run `stika evaluate`"
        )
    if not isinstance(scored_digest, str) or not scored_digest:
        raise ValidationError(
            "Scorecard is missing candidate source digest provenance; re-run `stika evaluate`"
        )
    if not isinstance(candidate_source_digest, str) or not candidate_source_digest:
        raise ValidationError(
            "Current candidate source digest is unavailable; re-run `stika evaluate`"
        )
    if scored_commit != "worktree":
        if not isinstance(candidate_commit, str) or not candidate_commit:
            raise ValidationError(
                "Current candidate commit is unavailable; re-run `stika evaluate`"
            )
        if not (scored_commit.startswith(candidate_commit) or candidate_commit.startswith(scored_commit)):
            raise ValidationError(
                f"Scorecard candidate commit {scored_commit} does not match HEAD {candidate_commit}; re-run `stika evaluate`"
            )
    if scored_digest != candidate_source_digest:
        raise ValidationError(
            "Skill files changed since the scorecard was written (candidate source digest mismatch); re-run `stika evaluate`"
        )


def _git(repo: Path, args: list[str], *, executor: Callable[..., Any] = run_command) -> subprocess.CompletedProcess[str]:
    try:
        return executor(["git", *args], cwd=repo)
    except TypeError:
        # Small test doubles often accept only argv/cwd positionally.
        return executor(["git", *args], repo)


def promote(
    repo: str | Path,
    scorecard: Mapping[str, Any],
    *,
    paths: Sequence[str | Path],
    gates: Iterable[Mapping[str, Any]] | None = None,
    override: bool = False,
    override_reason: str | None = None,
    confirm: bool | Callable[[PromotionReport], bool] = False,
    result: str = "kept",
    message: str | None = None,
    executor: Callable[..., Any] = run_command,
) -> dict[str, Any]:
    """Commit only explicit ``paths`` after gate and confirmation checks.

    ``confirm`` defaults to false so programmatic callers cannot accidentally
    create a commit.  The function does not call any remote Git command.
    """

    root = Path(repo)
    report = check_promotion(scorecard, gates, override=override, override_reason=override_reason)
    if not report.admissible:
        return {"committed": False, "reason": "promotion gates failed", "report": report.as_dict()}
    if callable(confirm):
        approved = bool(confirm(report))
    else:
        approved = bool(confirm)
    if not approved:
        return {"committed": False, "reason": "confirmation required", "report": report.as_dict()}
    if not paths:
        raise ValidationError("Promotion requires at least one explicit path")
    clean_paths = [str(Path(path)) for path in paths]
    # Explicit ``--`` prevents a path beginning with '-' from becoming a Git option.
    _git(root, ["add", "--", *clean_paths], executor=executor)
    provenance = scorecard.get("provenance", {})
    if not isinstance(provenance, Mapping):
        provenance = {}
    hypothesis = provenance.get("hypothesis")
    trailers = []
    if hypothesis:
        trailers.append(f"Stika-Hypothesis: {hypothesis}")
    trailers.append("Stika-Suite: " + str(scorecard.get("suite_id", "unknown")))
    trailers.append("Stika-Scorecard: " + str(scorecard.get("suite_digest", "unknown")))
    for key, trailer in (
        ("candidate_commit", "Stika-Candidate"),
        ("environment_digest", "Stika-Environment"),
    ):
        if provenance.get(key):
            trailers.append(f"{trailer}: {provenance[key]}")
    trailers.append(f"Stika-Result: {result}")
    if message is None:
        subject = f"Keep hypothesis {hypothesis}" if hypothesis else "Promote evaluated skill candidate"
        statement = provenance.get("statement")
        message = f"{subject}\n\n{statement}" if statement else subject
    commit_message = message.rstrip() + "\n\n" + "\n".join(trailers)
    _git(root, ["commit", "-m", commit_message], executor=executor)
    head = _git(root, ["rev-parse", "HEAD"], executor=executor).stdout.strip()
    return {"committed": True, "commit": head, "paths": clean_paths, "report": report.as_dict()}


__all__ = ["PromotionReport", "check_promotion", "evaluate_gates", "promote", "verify_scorecard_freshness"]
