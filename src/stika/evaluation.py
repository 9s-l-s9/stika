"""Evaluation suites, graders, and deterministic scorecards.

The module deliberately keeps evaluation independent of a particular agent
runner.  A runner is any callable that accepts an :class:`EvalCase`, a
repetition number and (optionally) a :class:`~stika.workspace.TaskWorkspace`,
returning a ``HarnessExecution`` (preferred; carries the duration), a
``HarnessResult``, a string, or a mapping with an ``output`` key.  This makes
it useful both to the CLI subprocess adapter and to small fixture runners in
tests.

Three outcomes are kept apart throughout, because conflating them is the
easiest way to publish a misleading experiment:

``ok``            the agent ran and every grader produced a score;
``run_failed``    the agent crashed or timed out — a task failure, scored 0;
``grader_failed`` the measurement failed — excluded from the score entirely
                  and reported as ``invalid_rate``.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import math
import os
import re
import shlex
import shutil
import subprocess
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

from .errors import GraderError, ValidationError
from .harness import HarnessExecution
from .models import CaseResult, EvalCase, EvalSuite, HarnessResult
from .util import stable_json
from .workspace import TaskWorkspace, WorkspaceProvider, safe_relative


Runner = Callable[..., Any]
Judge = Callable[..., Any]

SCORECARD_SCHEMA_VERSION = 4
COMMAND_GRADER_TYPES = frozenset({"command", "shell"})
FILE_GRADER_TYPES = frozenset({"file", "artifact"})
HUMAN_GRADER_TYPES = frozenset({"human", "manual"})
JUDGE_GRADER_TYPES = frozenset({"llm", "llm_judge", "judge"})
TEXT_GRADER_TYPES = frozenset(
    {"contains", "substring", "not_contains", "absent", "equals", "exact", "regex", "matches", "json", "json_path"}
)
KNOWN_GRADER_TYPES = (
    TEXT_GRADER_TYPES | COMMAND_GRADER_TYPES | FILE_GRADER_TYPES | HUMAN_GRADER_TYPES | JUDGE_GRADER_TYPES
)
# Graders that can only run against a task workspace.
WORKSPACE_GRADER_TYPES = FILE_GRADER_TYPES

SECONDARY_METRICS = ("cost", "tokens", "latency_seconds", "crash_rate", "invalid_rate")
DIRECTIONS = ("higher", "lower")
COMMAND_SCORING = ("returncode", "json")


@dataclass(frozen=True)
class GateResult:
    """The result of evaluating one advisory promotion gate."""

    name: str
    passed: bool
    actual: float | None
    expected: float | None
    operator: str
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class GraderContext:
    """Everything a grader may read besides the agent's text output.

    ``root`` is the experiment root — the directory the suite was loaded from,
    identical for baseline and candidate.  Grader scripts and expected results
    are resolved against it so that a candidate cannot change its own marking
    scheme mid-comparison.
    """

    case: EvalCase
    repetition: int = 1
    workspace: Path | None = None
    root: Path | None = None
    side: str = "candidate"


def _mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValidationError(f"{where} must be a mapping")
    return value


def _nonempty(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{where} must be a non-empty string")
    return value


def _normalise_grader(raw: Any, where: str) -> dict[str, Any]:
    item = dict(_mapping(raw, where))
    kind = item.get("type", item.get("kind", item.get("grader")))
    kind = _nonempty(kind, f"{where}.type").lower()
    item["type"] = kind
    if "id" not in item:
        item["id"] = kind
    _nonempty(item["id"], f"{where}.id")
    if kind not in KNOWN_GRADER_TYPES:
        raise ValidationError(f"{where}.type is not a supported grader kind: {kind}")
    if kind in {"contains", "not_contains", "equals", "exact", "regex", "matches"} and "value" not in item:
        raise ValidationError(f"{where} requires value")
    if kind in COMMAND_GRADER_TYPES:
        if not item.get("command"):
            raise ValidationError(f"{where} requires command")
        scoring = str(item.get("scoring", "returncode")).lower()
        if scoring not in COMMAND_SCORING:
            raise ValidationError(f"{where}.scoring must be one of: {', '.join(COMMAND_SCORING)}")
        item["scoring"] = scoring
    if kind in FILE_GRADER_TYPES:
        safe_relative(item.get("path", ""), where=f"{where}.path")
    return item


def _string_list(value: Any, where: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise ValidationError(f"{where} must be a list of paths")
    return tuple(_nonempty(item, f"{where}[{index}]") for index, item in enumerate(value))


def load_suite(path: str | Path) -> EvalSuite:
    """Load and validate a YAML evaluation suite.

    The accepted format is intentionally small and forwards-compatible.  A
    suite must contain ``id``, ``primary_metric`` and ``cases``; it may contain
    ``direction`` (``higher`` by default, or ``lower``) and ``gates``.  Cases
    contain ``id``, ``prompt``, optional ``repetitions``, optional ``fixtures``
    and ``artifacts``, and a list of ``graders``.  ``primary_metric`` must name
    a grader id used by at least one case, or ``overall``.
    """

    suite_path = Path(path)
    try:
        text = suite_path.read_text(encoding="utf-8")
        import yaml  # type: ignore[import-not-found]

        raw = yaml.safe_load(text)
    except OSError as exc:
        raise ValidationError(f"Cannot read evaluation suite {suite_path}: {exc}") from exc
    except ModuleNotFoundError:
        # PyYAML is a project dependency, but keeping the import lazy allows
        # non-suite commands (and minimal installations) to use Stika.  JSON
        # is a valid YAML 1.2 subset and provides a useful dependency-free
        # interchange format.
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValidationError("PyYAML is required to load non-JSON evaluation suites") from exc
    except Exception as exc:
        # Do not expose parser implementation details as a hard dependency in
        # the public error type; PyYAML's YAMLError is intentionally caught by
        # this narrow call boundary.
        if exc.__class__.__name__ == "YAMLError":
            raise ValidationError(f"Invalid YAML in evaluation suite {suite_path}: {exc}") from exc
        raise
    root = _mapping(raw, "suite")
    suite_id = _nonempty(root.get("id", suite_path.stem), "suite.id")
    raw_cases = root.get("cases")
    if not isinstance(raw_cases, Sequence) or isinstance(raw_cases, (str, bytes)) or not raw_cases:
        raise ValidationError("suite.cases must be a non-empty list")
    cases: list[EvalCase] = []
    seen: set[str] = set()
    for index, raw_case in enumerate(raw_cases):
        where = f"suite.cases[{index}]"
        item = _mapping(raw_case, where)
        case_id = _nonempty(item.get("id"), f"{where}.id")
        if case_id in seen:
            raise ValidationError(f"Duplicate evaluation case id: {case_id}")
        seen.add(case_id)
        prompt = _nonempty(item.get("prompt", item.get("input")), f"{where}.prompt")
        repetitions = item.get("repetitions", 1)
        if isinstance(repetitions, bool) or not isinstance(repetitions, int) or repetitions < 1:
            raise ValidationError(f"{where}.repetitions must be a positive integer")
        raw_graders = item.get("graders", item.get("grader", []))
        if isinstance(raw_graders, Mapping):
            raw_graders = [raw_graders]
        if not isinstance(raw_graders, Sequence) or isinstance(raw_graders, (str, bytes)):
            raise ValidationError(f"{where}.graders must be a list")
        graders = tuple(_normalise_grader(g, f"{where}.graders[{i}]") for i, g in enumerate(raw_graders))
        grader_ids = [str(g["id"]) for g in graders]
        if len(set(grader_ids)) != len(grader_ids):
            raise ValidationError(f"{where} has duplicate grader ids; each id must score a case at most once")
        fixtures = item.get("fixtures")
        if fixtures is not None:
            safe_relative(fixtures, where=f"{where}.fixtures")
        artifacts = _string_list(item.get("artifacts"), f"{where}.artifacts")
        for name in artifacts:
            safe_relative(name, where=f"{where}.artifacts")
        cases.append(
            EvalCase(
                id=case_id,
                prompt=prompt,
                graders=graders,
                repetitions=repetitions,
                fixtures=fixtures,
                artifacts=artifacts,
            )
        )
    gates = root.get("gates", ())
    if gates is None:
        gates = ()
    if not isinstance(gates, Sequence) or isinstance(gates, (str, bytes)):
        raise ValidationError("suite.gates must be a list")
    normalised_gates = tuple(dict(_mapping(g, f"suite.gates[{i}]")) for i, g in enumerate(gates))
    primary_metric = _nonempty(root.get("primary_metric"), "suite.primary_metric").strip()
    grader_ids = {str(g["id"]) for case in cases for g in case.graders}
    if primary_metric != "overall" and primary_metric not in grader_ids:
        raise ValidationError(
            f"suite.primary_metric {primary_metric!r} must be a grader id used by at least one case, or 'overall'"
        )
    direction = root.get("direction", "higher")
    if not isinstance(direction, str) or direction not in DIRECTIONS:
        raise ValidationError("suite.direction must be 'higher' or 'lower'")
    return EvalSuite(
        id=suite_id,
        cases=tuple(cases),
        primary_metric=primary_metric,
        direction=direction,
        gates=normalised_gates,
    )


def suite_uses_workspace(suite: EvalSuite) -> bool:
    """True when the suite needs a task workspace to be evaluated at all.

    Text-only suites keep the cheaper path: no temporary directory per
    case-repetition and the harness still runs in the skill root.
    """

    for case in suite.cases:
        if case.fixtures or case.artifacts:
            return True
        if any(_grader_type(g) in WORKSPACE_GRADER_TYPES for g in case.graders):
            return True
        if any("{workspace}" in " ".join(_command_argv(g)) for g in case.graders if _grader_type(g) in COMMAND_GRADER_TYPES):
            return True
    return False


def suite_digest(suite: EvalSuite) -> str:
    """Return a stable digest of the suite definition."""

    payload = {
        "id": suite.id,
        "primary_metric": suite.primary_metric,
        "direction": suite.direction,
        "cases": [asdict(c) for c in suite.cases],
        "gates": list(suite.gates),
    }
    return hashlib.sha256(stable_json(payload).encode()).hexdigest()


# --------------------------------------------------------------------------- preflight


def _grader_type(grader: Mapping[str, Any]) -> str:
    return str(grader.get("type", grader.get("kind", "contains"))).lower()


def _grader_id(grader: Mapping[str, Any]) -> str:
    return str(grader.get("id", grader.get("type", "grader")))


def _command_argv(grader: Mapping[str, Any]) -> list[str]:
    command = grader.get("command")
    argv = shlex.split(command) if isinstance(command, str) else list(command or ())
    return [str(part) for part in argv]


def validate_suite(
    suite: EvalSuite,
    *,
    root: Path | None = None,
    allow_command_graders: bool = False,
    judge: Judge | None = None,
    workspaces: bool = False,
) -> None:
    """Refuse an experiment that cannot be measured, before anything runs.

    A broken grader, a missing executable, an absent fixture directory or an
    unconfigured judge is a setup failure.  Discovering it after the agent has
    already run wastes the run and, worse, tempts the reader to interpret the
    resulting zeros as skill quality.
    """

    for case in suite.cases:
        if case.fixtures:
            relative = safe_relative(case.fixtures, where=f"case {case.id!r} fixtures")
            if root is not None and not (root / relative).is_dir():
                raise ValidationError(
                    f"Case {case.id!r} declares fixtures {case.fixtures!r}, which is not a directory under {root}"
                )
            if not workspaces:
                raise ValidationError(
                    f"Case {case.id!r} declares fixtures but this evaluation has no task workspace"
                )
        if case.artifacts and not workspaces:
            raise ValidationError(
                f"Case {case.id!r} declares artifacts but this evaluation has no task workspace"
            )
        for grader in case.graders:
            kind = _grader_type(grader)
            where = f"grader {_grader_id(grader)!r} of case {case.id!r}"
            if kind in COMMAND_GRADER_TYPES and not allow_command_graders:
                raise ValidationError(
                    f"Command graders run on the host; pass --allow-command-graders to run "
                    f"grader {_grader_id(grader)!r} of case {case.id!r}"
                )
            if kind in WORKSPACE_GRADER_TYPES and not workspaces:
                raise ValidationError(f"{where} needs a task workspace; declare artifacts or fixtures on the case")
            if kind in JUDGE_GRADER_TYPES and judge is None:
                raise ValidationError(f"{where} is an LLM judge, but no judge harness is configured")
            if kind in COMMAND_GRADER_TYPES:
                argv = _command_argv(grader)
                if not argv:
                    raise ValidationError(f"{where} requires a non-empty command")
                executable = argv[0]
                if "{" in executable:  # resolved per case at run time
                    continue
                if not (shutil.which(executable) or Path(executable).is_file()):
                    raise ValidationError(f"{where} needs an executable that is not installed: {executable}")
            if kind in {"regex", "matches"}:
                try:
                    re.compile(str(grader.get("value", "")))
                except re.error as exc:
                    raise ValidationError(f"{where} has an invalid regular expression: {exc}") from exc


# --------------------------------------------------------------------------- runner plumbing


def _text_output(value: Any) -> str:
    if isinstance(value, HarnessExecution):
        value = value.result
    if isinstance(value, HarnessResult):
        return value.output
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        return str(value.get("output", value.get("response", "")))
    return str(getattr(value, "output", value))


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        try:
            return float(value)
        except (TypeError, ValueError):
            return None
    return float(value)


def _usage_and_latency(value: Any) -> tuple[dict[str, float], float | None]:
    """Extract the universal secondary metrics from a runner response."""

    latency: float | None = None
    raw_usage: Any = None
    if isinstance(value, HarnessExecution):
        latency = float(value.duration_seconds)
        raw_usage = value.result.usage
    elif isinstance(value, HarnessResult):
        raw_usage = value.usage
    elif isinstance(value, Mapping):
        raw_usage = value.get("usage")
        latency = _number(value.get("latency_seconds", value.get("duration_seconds")))
    else:
        raw_usage = getattr(value, "usage", None)
    usage: dict[str, float] = {}
    if isinstance(raw_usage, Mapping):
        for key, item in raw_usage.items():
            number = _number(item)
            if number is not None:
                usage[str(key)] = number
    return usage, latency


def _positional_count(func: Callable[..., Any]) -> int | None:
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):
        return None
    return len([p for p in signature.parameters.values() if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)])


def _call_runner(runner: Runner, case: EvalCase, repetition: int, workspace: TaskWorkspace | None) -> Any:
    """Call runners with the canonical or a convenient shorter signature."""

    count = _positional_count(runner)
    if count is None:
        return runner(case, repetition, workspace)
    if count <= 1:
        return runner(case)
    if count == 2:
        return runner(case, repetition)
    return runner(case, repetition, workspace)


# --------------------------------------------------------------------------- graders


def _value_text(output: str, grader: Mapping[str, Any]) -> str:
    value = grader.get("value", grader.get("expected", ""))
    return str(value)


def _substitute(argv: Sequence[str], context: GraderContext | None) -> list[str]:
    replacements = {
        "workspace": str(context.workspace) if context and context.workspace else "",
        "root": str(context.root) if context and context.root else "",
        "case_id": context.case.id if context else "",
        "repetition": str(context.repetition) if context else "",
    }
    resolved: list[str] = []
    for part in argv:
        text = str(part)
        for name, value in replacements.items():
            token = "{" + name + "}"
            if token in text:
                if not value:
                    raise GraderError(f"Command grader uses {token} but no value is available for this evaluation")
                text = text.replace(token, value)
        resolved.append(text)
    return resolved


def _command_score(grader: Mapping[str, Any], completed: subprocess.CompletedProcess[str]) -> float:
    scoring = str(grader.get("scoring", "returncode")).lower()
    if scoring == "json":
        if completed.returncode:
            detail = completed.stderr.strip() or completed.stdout.strip() or "no output"
            raise GraderError(f"Command grader exited with status {completed.returncode}: {detail}")
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            raise GraderError(f"Command grader did not print a JSON object: {exc}") from exc
        if not isinstance(payload, Mapping) or "score" not in payload:
            raise GraderError("Command grader JSON must be an object with a 'score' field")
        value = payload["score"]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise GraderError(f"Command grader score must be a number, got {value!r}")
        score = float(value)
        if not math.isfinite(score) or not 0.0 <= score <= 1.0:
            raise GraderError(f"Command grader score must be a finite value in 0..1, got {score!r}")
        return score
    expected_returncode = int(grader.get("returncode", 0))
    passed = completed.returncode == expected_returncode
    if passed and "contains" in grader:
        passed = str(grader["contains"]) in completed.stdout
    return 1.0 if passed else 0.0


def _run_command_grader(output: str, grader: Mapping[str, Any], context: GraderContext | None) -> float:
    argv = _substitute(_command_argv(grader), context)
    if not argv:
        raise GraderError("Command grader requires a non-empty command")
    cwd = grader.get("cwd")
    if cwd is None and context is not None and context.workspace is not None:
        cwd = str(context.workspace)
    env = dict(os.environ)
    if context is not None:
        env.update(
            {
                "STIKA_CASE_ID": context.case.id,
                "STIKA_REPETITION": str(context.repetition),
                "STIKA_SIDE": context.side,
            }
        )
        if context.workspace is not None:
            env["STIKA_WORKSPACE"] = str(context.workspace)
        if context.root is not None:
            env["STIKA_ROOT"] = str(context.root)
    try:
        completed = subprocess.run(
            argv,
            input=output,
            text=True,
            capture_output=True,
            cwd=cwd,
            env=env,
            timeout=float(grader.get("timeout", 60)),
            check=False,
        )
    except FileNotFoundError as exc:
        raise GraderError(f"Command grader executable not found: {argv[0]}") from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GraderError(f"Command grader failed to run: {exc}") from exc
    return _command_score(grader, completed)


def grade_file(grader: Mapping[str, Any], context: GraderContext | None) -> float:
    """Check a file the agent was expected to produce in the task workspace."""

    if context is None or context.workspace is None:
        raise GraderError("File graders require a task workspace; declare artifacts on the case")
    relative = safe_relative(str(grader.get("path", "")), where="file grader path")
    target = context.workspace / relative
    if not target.is_file():
        return 0.0
    if grader.get("exists") is False:
        return 0.0
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise GraderError(f"File grader could not read {relative}: {exc}") from exc
    checks: list[bool] = [target.stat().st_size >= int(grader.get("min_bytes", 1))]
    if "contains" in grader:
        checks.append(str(grader["contains"]) in text)
    if "not_contains" in grader:
        checks.append(str(grader["not_contains"]) not in text)
    if "regex" in grader:
        try:
            checks.append(re.search(str(grader["regex"]), text, flags=re.MULTILINE) is not None)
        except re.error as exc:
            raise GraderError(f"File grader has an invalid regular expression: {exc}") from exc
    if "equals" in grader:
        checks.append(text == str(grader["equals"]))
    return 1.0 if all(checks) else 0.0


def grade_deterministic(output: str, grader: Mapping[str, Any], *, context: GraderContext | None = None) -> float:
    """Evaluate a deterministic grader and return a normalized 0..1 score."""

    kind = str(grader.get("type", grader.get("kind", "contains"))).lower()
    expected = _value_text(output, grader)
    if kind in {"contains", "substring"}:
        passed = expected in output
    elif kind in {"not_contains", "absent"}:
        passed = expected not in output
    elif kind in {"equals", "exact"}:
        passed = output == expected
    elif kind in {"regex", "matches"}:
        try:
            passed = re.search(expected, output, flags=re.MULTILINE) is not None
        except re.error as exc:
            raise GraderError(f"Invalid regular expression {expected!r}: {exc}") from exc
    elif kind in {"json", "json_path"}:
        try:
            actual: Any = json.loads(output)
        except json.JSONDecodeError:
            return 0.0
        path = grader.get("path", "")
        for part in str(path).strip(".").split(".") if path else []:
            try:
                actual = actual[int(part)] if isinstance(actual, list) else actual[part]
            except (KeyError, IndexError, TypeError, ValueError):
                return 0.0
        expected_value = grader.get("value", grader.get("expected"))
        passed = actual == expected_value
    elif kind in FILE_GRADER_TYPES:
        return grade_file(grader, context)
    elif kind in COMMAND_GRADER_TYPES:
        return _run_command_grader(output, grader, context)
    else:
        raise GraderError(f"Unknown deterministic grader type: {kind}")
    return 1.0 if passed else 0.0


def _parse_judge_score(value: Any) -> float:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        score = float(value)
    elif isinstance(value, Mapping):
        return _parse_judge_score(value.get("score", value.get("value", value.get("rating"))))
    else:
        text = str(value).strip()
        try:
            parsed = json.loads(text)
            if parsed != text:
                return _parse_judge_score(parsed)
        except (TypeError, json.JSONDecodeError):
            pass
        match = re.search(r"(?:score|rating)\s*[:=]\s*(-?\d+(?:\.\d+)?)", text, flags=re.I)
        if not match:
            match = re.search(r"-?\d+(?:\.\d+)?", text)
        if not match:
            raise GraderError("LLM judge response does not contain a numeric score")
        score = float(match.group(1) if match.lastindex else match.group(0))
    if not math.isfinite(score):
        raise GraderError(f"LLM judge returned a non-finite score: {score!r}")
    return max(0.0, min(1.0, score / 10.0 if score > 1 else score))


def grade_human(
    output: str,
    grader: Mapping[str, Any],
    *,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> float:
    """Prompt for a human score, unless a score was supplied in the config."""

    if "score" in grader:
        return _parse_judge_score(grader["score"])
    minimum = float(grader.get("min", 0))
    maximum = float(grader.get("max", 1))
    output_fn(str(grader.get("question", "Score this response")))
    output_fn(output)
    raw = input_fn(f"Score ({minimum:g}-{maximum:g}): ")
    try:
        score = float(raw)
    except ValueError as exc:
        raise GraderError("Human grader score must be numeric") from exc
    if maximum <= minimum or not minimum <= score <= maximum:
        raise GraderError(f"Human grader score must be between {minimum:g} and {maximum:g}")
    return (score - minimum) / (maximum - minimum)


def grade_llm(output: str, grader: Mapping[str, Any], *, judge: Judge, case: EvalCase | None = None) -> float:
    """Run a configured judge callable and normalize its score to 0..1."""

    prompt = str(grader.get("prompt") or grader.get("rubric") or "Score the response from 0 to 1.")
    request = {"case_id": case.id if case else None, "rubric": prompt, "output": output}
    if case is not None and grader.get("include_task", True):
        request["task"] = case.prompt
    try:
        count = _positional_count(judge)
        response = judge(request) if count is None or count <= 1 else judge(prompt, output)
    except (TypeError, ValueError):
        response = judge(request)
    return _parse_judge_score(response.output if isinstance(response, HarnessResult) else response)


def grade_output(
    output: str,
    grader: Mapping[str, Any],
    *,
    judge: Judge | None = None,
    case: EvalCase | None = None,
    context: GraderContext | None = None,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> float:
    kind = str(grader.get("type", grader.get("kind", "contains"))).lower()
    if kind in HUMAN_GRADER_TYPES:
        return grade_human(output, grader, input_fn=input_fn, output_fn=output_fn)
    if kind in JUDGE_GRADER_TYPES:
        if judge is None:
            raise GraderError("An LLM judge is required for this grader")
        return grade_llm(output, grader, judge=judge, case=case)
    return grade_deterministic(output, grader, context=context)


# --------------------------------------------------------------------------- running


@contextmanager
def _workspace_for(
    workspaces: WorkspaceProvider | None, case: EvalCase, repetition: int
) -> Iterator[TaskWorkspace | None]:
    if workspaces is None:
        yield None
        return
    with workspaces.open(case, repetition) as workspace:
        yield workspace


def _stderr_of(response: Any) -> str:
    return response.stderr if isinstance(response, HarnessExecution) else ""


def evaluate_suite(
    suite: EvalSuite,
    runner: Runner,
    *,
    judge: Judge | None = None,
    run_id: str = "evaluation",
    allow_command_graders: bool = False,
    workspaces: WorkspaceProvider | None = None,
    root: Path | None = None,
    side: str = "candidate",
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> list[CaseResult]:
    """Run every case/repetition and return sanitized per-case scores.

    The suite is validated first: a grader that cannot run is a setup failure
    and stops the evaluation before any agent is invoked.  Once running, an
    agent that crashes yields ``run_failed`` with every grader scored ``0.0``,
    while a grader that breaks yields ``grader_failed``, whose scores are
    excluded from the aggregate rather than counted as zeros.
    """

    validate_suite(
        suite,
        root=root,
        allow_command_graders=allow_command_graders,
        judge=judge,
        workspaces=workspaces is not None,
    )
    results: list[CaseResult] = []
    for case in suite.cases:
        for repetition in range(1, case.repetitions + 1):
            current_id = f"{run_id}:{case.id}:{repetition}"
            results.append(
                _run_case(
                    case,
                    repetition,
                    runner,
                    current_id,
                    judge=judge,
                    workspaces=workspaces,
                    root=root,
                    side=side,
                    input_fn=input_fn,
                    output_fn=output_fn,
                )
            )
    return results


def _run_case(
    case: EvalCase,
    repetition: int,
    runner: Runner,
    current_id: str,
    *,
    judge: Judge | None,
    workspaces: WorkspaceProvider | None,
    root: Path | None,
    side: str,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> CaseResult:
    zeros = {_grader_id(grader): 0.0 for grader in case.graders}
    usage: dict[str, float] = {}
    latency: float | None = None
    with _workspace_for(workspaces, case, repetition) as workspace:
        evidence = str(workspace.evidence) if workspace and workspace.evidence else None
        try:
            response = _call_runner(runner, case, repetition, workspace)
        except Exception as exc:  # the agent failed: a task outcome, scored zero
            if workspace is not None:
                produced, missing = workspace.collect()
                workspace.write_evidence(output="", record={"status": "run_failed", "error": str(exc)})
            else:
                produced, missing = (), tuple(case.artifacts)
            return CaseResult(
                case.id,
                repetition,
                "",
                zeros,
                current_id,
                error=str(exc),
                usage=usage,
                latency_seconds=latency,
                status="run_failed",
                produced_artifacts=produced,
                missing_artifacts=missing,
                evidence=evidence,
            )
        usage, latency = _usage_and_latency(response)
        output = _text_output(response)
        produced: tuple[str, ...] = ()
        missing: tuple[str, ...] = ()
        if workspace is not None:
            produced, missing = workspace.collect()
        context = GraderContext(
            case=case,
            repetition=repetition,
            workspace=workspace.root if workspace else None,
            root=Path(root) if root is not None else None,
            side=side,
        )
        try:
            scores = {
                _grader_id(grader): grade_output(
                    output,
                    grader,
                    judge=judge,
                    case=case,
                    context=context,
                    input_fn=input_fn,
                    output_fn=output_fn,
                )
                for grader in case.graders
            }
        except Exception as exc:  # the measurement failed: excluded, not zeroed
            if workspace is not None:
                workspace.write_evidence(
                    output=output,
                    stderr=_stderr_of(response),
                    record={"status": "grader_failed", "error": str(exc)},
                )
            return CaseResult(
                case.id,
                repetition,
                output,
                zeros,
                current_id,
                error=str(exc),
                usage=usage,
                latency_seconds=latency,
                status="grader_failed",
                produced_artifacts=produced,
                missing_artifacts=missing,
                evidence=evidence,
            )
        if workspace is not None:
            workspace.write_evidence(
                output=output,
                stderr=_stderr_of(response),
                record={"status": "ok", "scores": dict(sorted(scores.items()))},
            )
        return CaseResult(
            case.id,
            repetition,
            output,
            scores,
            current_id,
            usage=usage,
            latency_seconds=latency,
            status="ok",
            produced_artifacts=produced,
            missing_artifacts=missing,
            evidence=evidence,
        )


# --------------------------------------------------------------------------- aggregation


def _tokens(usage: Mapping[str, float]) -> float:
    if "tokens" in usage:
        return float(usage["tokens"])
    return float(usage.get("input_tokens", 0.0)) + float(usage.get("output_tokens", 0.0))


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def aggregate_results(results: Iterable[CaseResult]) -> dict[str, float]:
    """Aggregate per-case results into grader means plus universal secondaries.

    Every distinct case carries the same weight regardless of how many graders
    or repetitions it has: scores are averaged over a case's repetitions first,
    then over cases.  Without that, adding a grader to one case or repeating it
    twice would quietly change what the primary metric means.

    ``run_failed`` case-repetitions score ``0.0`` — the agent genuinely failed
    the task.  ``grader_failed`` case-repetitions are dropped from every score
    denominator and surface as ``invalid_rate`` instead, because a broken
    measurement is missing data, not a bad result.
    """

    items = list(results)
    measured = [r for r in items if r.measured]
    order: list[str] = []
    by_case: dict[str, list[CaseResult]] = {}
    for result in items:
        if result.case_id not in by_case:
            order.append(result.case_id)
            by_case[result.case_id] = []
        by_case[result.case_id].append(result)

    grader_ids = sorted({name for result in measured for name in result.scores})
    metrics: dict[str, float] = {}
    for name in grader_ids:
        case_means = []
        for case_id in order:
            reps = [float(r.scores[name]) for r in by_case[case_id] if r.measured and name in r.scores]
            mean = _mean(reps)
            if mean is not None:
                case_means.append(mean)
        overall = _mean(case_means)
        if overall is not None:
            metrics[name] = overall

    case_overalls: list[float] = []
    for case_id in order:
        reps = [_mean(list(r.scores.values())) for r in by_case[case_id] if r.measured and r.scores]
        rep_means = [value for value in reps if value is not None]
        mean = _mean(rep_means)
        if mean is not None:
            case_overalls.append(mean)
    metrics["overall"] = _mean(case_overalls) or 0.0

    metrics["cost"] = float(sum(float(r.usage.get("cost", 0.0)) for r in items))
    metrics["tokens"] = float(sum(_tokens(r.usage) for r in items))
    latencies = [float(r.latency_seconds) for r in items if r.latency_seconds is not None]
    metrics["latency_seconds"] = _mean(latencies) or 0.0
    total = len(items)
    metrics["crash_rate"] = (sum(1 for r in items if r.status == "run_failed") / total) if total else 0.0
    metrics["invalid_rate"] = (sum(1 for r in items if r.status == "grader_failed") / total) if total else 0.0
    return metrics


def primary_value(metrics: Mapping[str, Any], suite: EvalSuite) -> float:
    """Return the value of the suite's primary metric from an aggregate."""

    try:
        return float(metrics[suite.primary_metric])
    except KeyError as exc:
        raise ValidationError(f"Primary metric {suite.primary_metric!r} is missing from the metrics") from exc


def _improved(delta: float | None, direction: str) -> bool | None:
    if delta is None or delta == 0:
        return None
    return delta > 0 if direction == "higher" else delta < 0


_PUBLIC_STATUS = {"ok": "passed", "run_failed": "crashed", "grader_failed": "invalid"}


def _public_cases(results: Iterable[CaseResult]) -> list[dict[str, Any]]:
    return [
        {
            "case_id": r.case_id,
            "repetition": r.repetition,
            "scores": dict(sorted(r.scores.items())) if r.measured else {},
            "status": _PUBLIC_STATUS.get(r.status, r.status),
            "artifacts": {"produced": list(r.produced_artifacts), "missing": list(r.missing_artifacts)},
        }
        for r in sorted(results, key=lambda x: (x.case_id, x.repetition))
    ]


def _validity(results: Sequence[CaseResult]) -> dict[str, Any]:
    total = len(results)
    invalid = [r for r in results if r.status == "grader_failed"]
    return {
        "case_repetitions": total,
        "measured": total - len(invalid),
        "invalid": len(invalid),
        "run_failed": sum(1 for r in results if r.status == "run_failed"),
        "invalid_cases": sorted({r.case_id for r in invalid}),
    }


def has_comparable_delta(scorecard: Mapping[str, Any], metric: str | None = None) -> bool:
    """Older scorecards may carry numeric score deltas despite a reported grader failure."""

    validity = scorecard.get("validity")
    return metric in SECONDARY_METRICS or not isinstance(validity, Mapping) or validity.get("complete", True)


def compare_results(
    baseline: Sequence[CaseResult],
    candidate: Sequence[CaseResult],
    *,
    expected_pairs: set[tuple[str, int]] | None = None,
) -> dict[str, Any]:
    if expected_pairs is None:
        expected_pairs = {(r.case_id, r.repetition) for r in baseline}
    validity = {}
    for side, results in (("baseline", baseline), ("candidate", candidate)):
        pairs = {(r.case_id, r.repetition) for r in results}
        if pairs != expected_pairs or len(results) != len(pairs):
            raise ValidationError(f"Expected one {side} result for every planned case-repetition")
        validity[side] = _validity(results)
    complete = not (validity["baseline"]["invalid"] or validity["candidate"]["invalid"])
    baseline_metrics = aggregate_results(baseline)
    candidate_metrics = aggregate_results(candidate)
    # Include a grader even if all of its measurements failed on both sides.
    grader_names = {name for r in baseline for name in r.scores}
    names = sorted(grader_names | baseline_metrics.keys() | candidate_metrics.keys())
    deltas: dict[str, float | None] = dict.fromkeys(names)
    for name in baseline_metrics.keys() & candidate_metrics.keys():
        if complete or name in SECONDARY_METRICS:
            deltas[name] = candidate_metrics[name] - baseline_metrics[name]
    return {
        "validity": {**validity, "complete": complete},
        "baseline": baseline_metrics,
        "candidate": candidate_metrics,
        "delta": deltas,
        "baseline_cases": _public_cases(baseline),
        "candidate_cases": _public_cases(candidate),
    }


def build_scorecard(
    suite: EvalSuite,
    baseline: Sequence[CaseResult],
    candidate: Sequence[CaseResult],
    *,
    provenance: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a stable, sanitized comparison scorecard (no raw outputs).

    ``provenance`` is a single mapping (hypothesis, branch, statement,
    baseline_ref, candidate_ref, baseline_commit, candidate_commit,
    candidate_source_digest, environment_digest, harness, model, timestamp,
    ...); ``None`` values are dropped.
    """

    expected_pairs = {(case.id, rep) for case in suite.cases for rep in range(1, case.repetitions + 1)}
    comparison = compare_results(baseline, candidate, expected_pairs=expected_pairs)
    validity = comparison["validity"]
    for side in ("baseline", "candidate"):
        if validity[side]["case_repetitions"] and not validity[side]["measured"]:
            raise ValidationError(
                f"No {side} case-repetition could be measured: every grader failed. This is a setup "
                f"failure, not a result — fix the graders and re-run `stika evaluate`."
            )
    if validity["complete"]:
        baseline_primary = primary_value(comparison["baseline"], suite)
        candidate_primary = primary_value(comparison["candidate"], suite)
        delta = comparison["delta"][suite.primary_metric]
    else:
        baseline_primary = comparison["baseline"].get(suite.primary_metric)
        candidate_primary = comparison["candidate"].get(suite.primary_metric)
        delta = None
    card: dict[str, Any] = {
        "schema_version": SCORECARD_SCHEMA_VERSION,
        "suite_id": suite.id,
        "suite_digest": suite_digest(suite),
        "primary_metric": {"name": suite.primary_metric, "direction": suite.direction},
        "metrics": {k: comparison[k] for k in ("baseline", "candidate", "delta")},
        "primary": {
            "baseline": baseline_primary,
            "candidate": candidate_primary,
            "delta": delta,
            "improved": _improved(delta, suite.direction),
        },
        "validity": validity,
        "cases": {"baseline": comparison["baseline_cases"], "candidate": comparison["candidate_cases"]},
        "gates": [dict(g) for g in suite.gates],
        "provenance": {str(k): v for k, v in dict(provenance or {}).items() if v is not None},
    }
    return card


def run_experiment(
    suite: EvalSuite,
    baseline_runner: Runner,
    candidate_runner: Runner,
    *,
    judge: Judge | None = None,
    allow_command_graders: bool = False,
    provenance: Mapping[str, Any] | None = None,
    baseline_workspaces: WorkspaceProvider | None = None,
    candidate_workspaces: WorkspaceProvider | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Evaluate baseline and candidate with the same suite and build their card."""

    baseline = evaluate_suite(
        suite,
        baseline_runner,
        judge=judge,
        run_id="baseline",
        allow_command_graders=allow_command_graders,
        workspaces=baseline_workspaces,
        root=root,
        side="baseline",
    )
    candidate = evaluate_suite(
        suite,
        candidate_runner,
        judge=judge,
        run_id="candidate",
        allow_command_graders=allow_command_graders,
        workspaces=candidate_workspaces,
        root=root,
        side="candidate",
    )
    return build_scorecard(suite, baseline, candidate, provenance=provenance)


def scorecard_json(scorecard: Mapping[str, Any], *, indent: int = 2) -> str:
    return stable_json(scorecard, indent=indent) + "\n"
