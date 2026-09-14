"""Harness-neutral JSON-lines protocol and subprocess execution.

Protocol version 2 adds ``workspace`` and ``artifacts`` to the request: the
writable directory an agent should produce its files in, and the names of the
files the case expects.  Adapters written for version 1 keep working — the
fields are additive and absent when a suite declares no artifacts.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterable, Mapping

from .errors import HarnessError
from .guix import GuixSpec, build_guix_command, exclusive_guix_run, restricted_environment
from .models import HarnessProfile, HarnessRequest, HarnessResult
from .util import stable_json


PROTOCOL_VERSION = 2
TRACE_EVENT = "trace"
ARTIFACT_EVENT = "artifact"
RESULT_EVENT = "result"


@dataclass(frozen=True)
class HarnessExecution:
    """A parsed result plus subprocess details useful to tracking."""

    result: HarnessResult
    command: tuple[str, ...]
    stderr: str = ""
    duration_seconds: float = 0.0
    returncode: int = 0


def request_json(request: HarnessRequest) -> str:
    """Serialize a request as the one-line stdin protocol message."""

    payload = request.as_dict()
    payload.setdefault("protocol_version", PROTOCOL_VERSION)
    return stable_json(payload) + "\n"


def _event_type(event: Mapping[str, Any]) -> str:
    value = event.get("type", event.get("event"))
    return value if isinstance(value, str) else ""


def _number_map(value: Any, field: str) -> dict[str, float]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise HarnessError(f"Harness result field {field!r} must be an object")
    output: dict[str, float] = {}
    for key, item in value.items():
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise HarnessError(f"Harness result {field!r} values must be numbers")
        output[str(key)] = float(item)
    return output


def parse_events(lines: Iterable[str]) -> HarnessResult:
    """Parse JSON-lines trace/artifact events and exactly one final result."""

    traces: list[dict[str, Any]] = []
    artifacts: list[dict[str, str]] = []
    result_event: Mapping[str, Any] | None = None
    saw_any = False
    for line_number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        saw_any = True
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise HarnessError(f"Invalid harness JSON on line {line_number}: {exc.msg}") from exc
        if not isinstance(event, Mapping):
            raise HarnessError(f"Harness event on line {line_number} must be an object")
        kind = _event_type(event)
        if kind == TRACE_EVENT:
            if result_event is not None:
                raise HarnessError("Harness emitted an event after its result event")
            traces.append(dict(event))
        elif kind == ARTIFACT_EVENT:
            if result_event is not None:
                raise HarnessError("Harness emitted an event after its result event")
            nested = event.get("artifact")
            artifact_source = nested if isinstance(nested, Mapping) else event
            artifact = {
                str(k): str(v)
                for k, v in artifact_source.items()
                if k not in {"type", "event", "artifact"}
            }
            if not artifact.get("path") and not artifact.get("name"):
                raise HarnessError("Harness artifact event requires path or name")
            artifacts.append(artifact)
        elif kind == RESULT_EVENT:
            if result_event is not None:
                raise HarnessError("Harness emitted more than one result event")
            nested = event.get("result")
            result_event = nested if isinstance(nested, Mapping) else event
        else:
            raise HarnessError(
                f"Unknown harness event type on line {line_number}: {kind or '<missing>'}"
            )

    if not saw_any or result_event is None:
        raise HarnessError("Harness must emit trace/artifact events followed by exactly one result")
    output = result_event.get("output", result_event.get("text", ""))
    if not isinstance(output, str):
        raise HarnessError("Harness result output must be a string")
    event_artifacts = result_event.get("artifacts", [])
    if event_artifacts is None:
        event_artifacts = []
    if not isinstance(event_artifacts, list) or any(not isinstance(item, Mapping) for item in event_artifacts):
        raise HarnessError("Harness result artifacts must be a list of objects")
    artifacts.extend({str(k): str(v) for k, v in item.items()} for item in event_artifacts)
    event_traces = result_event.get("traces", [])
    if event_traces is not None:
        if not isinstance(event_traces, list) or any(not isinstance(item, Mapping) for item in event_traces):
            raise HarnessError("Harness result traces must be a list of objects")
        traces.extend(dict(item) for item in event_traces)
    return HarnessResult(
        output=output,
        metrics=_number_map(result_event.get("metrics"), "metrics"),
        artifacts=artifacts,
        traces=traces,
        usage=_number_map(result_event.get("usage"), "usage"),
    )


def _command_for_profile(profile: HarnessProfile, guix: GuixSpec | None) -> list[str]:
    if not profile.command:
        raise HarnessError("Harness command must not be empty")
    if guix is None:
        return list(profile.command)
    spec = replace(
        guix,
        command=tuple(profile.command),
        network=profile.network,
        allowed_env=profile.allowed_env,
    )
    return build_guix_command(spec)


def execute_harness(
    profile: HarnessProfile,
    request: HarnessRequest,
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    guix: GuixSpec | None = None,
) -> HarnessExecution:
    """Run a harness and parse its protocol output.

    Guix wrapping is explicit through ``guix``.  This keeps protocol tests and
    lightweight fixture runs usable on machines without Guix while production
    orchestration can require a pinned environment.
    """

    command = _command_for_profile(profile, guix)
    source_env = os.environ if env is None else env
    child_env = restricted_environment(profile.allowed_env, source_env)
    started = time.monotonic()
    try:
        lock = exclusive_guix_run() if guix is not None else _null_context()
        with lock:
            process = subprocess.Popen(
                command,
                cwd=cwd,
                env=child_env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                stdout, stderr = process.communicate(request_json(request), timeout=profile.timeout)
            except subprocess.TimeoutExpired as exc:
                process.kill()
                stdout, stderr = process.communicate()
                raise HarnessError(f"Harness timed out after {profile.timeout}s") from exc
    except FileNotFoundError as exc:
        raise HarnessError(f"Harness command not found: {command[0]}") from exc
    except OSError as exc:
        raise HarnessError(f"Could not start harness: {exc}") from exc
    duration = time.monotonic() - started
    if process.returncode:
        detail = stderr.strip() or stdout.strip() or "no output"
        raise HarnessError(f"Harness failed ({process.returncode}): {detail}")
    try:
        result = parse_events(stdout.splitlines())
    except HarnessError as exc:
        detail = f" ({stderr.strip()})" if stderr.strip() else ""
        raise HarnessError(f"Invalid harness protocol{detail}: {exc}") from exc
    return HarnessExecution(result, tuple(command), stderr, duration, process.returncode)


class _null_context:
    def __enter__(self) -> None:
        return None

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None
