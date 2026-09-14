"""Deterministic harness that replays previously recorded agent runs.

Two things are hard to do with a real agent in the loop: iterate on a grader,
and run an artifact-producing suite in CI.  Both want a fixed, offline input.
This adapter supplies one by replaying runs that were recorded earlier --
copying their artifacts into the task workspace and reporting their recorded
output and usage -- so graders can be developed and regression-tested against
byte-identical agent behaviour without a network, a key, or a bill.

It is deliberately *loud* about what it is.  Every run emits a ``trace`` event
naming the recording it replayed and sets ``metrics.replayed``, because the one
genuinely dangerous failure mode here is a replayed number being mistaken for a
fresh measurement.  A missing recording is never a silent success: without
``--strict`` it produces empty output with ``replayed = 0.0`` and a trace
saying so, and with ``--strict`` it fails the run outright.

Recording layout
----------------

::

    DIR/<case_id>/<repetition>/output.txt      # agent text output (optional, default "")
    DIR/<case_id>/<repetition>/artifacts/...   # copied into the task workspace
    DIR/<case_id>/<repetition>/usage.json      # optional {"cost":..,"input_tokens":..,..}

``DIR/<case_id>/`` may hold ``output.txt``/``artifacts/``/``usage.json``
directly; that case-level recording is the fallback used for every repetition
when no repetition-specific directory exists.  A repetition directory always
wins over it, which is what makes recorded variance across repetitions
replayable when it matters and ignorable when it does not.

Case identity
-------------

The case is resolved in this order, first hit wins:

1. ``metadata.case_id`` from the request (what Stika supplies);
2. ``metadata.case``;
3. the ``--case`` command-line argument;
4. ``prompt-<first 16 hex of sha256(prompt)>`` -- see :func:`prompt_case_id`.

The hash fallback exists so recordings can be made for ad-hoc ``stika run``
invocations that carry no case metadata at all; it is last because it changes
whenever the prompt is edited, which should invalidate a recording.

The repetition comes from ``metadata.repetition`` and defaults to 1.

Locating the recordings
-----------------------

A relative ``--recordings`` path is resolved against the request's
``skill_root``, not the process working directory: the adapter is started
*inside the task workspace*, a fresh temporary directory, so a relative path
would otherwise never resolve.  Recordings live in the skill repository beside
the suite that replays them, which also keeps ``.stika/config.toml`` free of
absolute machine-specific paths.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence


ARTIFACTS_DIR = "artifacts"
OUTPUT_FILE = "output.txt"
USAGE_FILE = "usage.json"


class ReplayError(ValueError):
    """A recording is unusable: missing under ``--strict``, malformed, or unsafe."""


@dataclass
class Replay:
    """What a replayed run reproduces, before it is turned into events."""

    case_id: str
    repetition: int
    recording: Path | None = None
    output: str = ""
    usage: dict[str, float] = field(default_factory=dict)
    artifacts: list[str] = field(default_factory=list)

    @property
    def replayed(self) -> bool:
        return self.recording is not None


def prompt_case_id(prompt: str) -> str:
    """Stable identity for a prompt with no case metadata attached."""

    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    return f"prompt-{digest[:16]}"


def _metadata(request: Mapping[str, Any]) -> Mapping[str, Any]:
    value = request.get("metadata")
    return value if isinstance(value, Mapping) else {}


def case_id_for(request: Mapping[str, Any], *, override: str = "") -> str:
    """Resolve the recording directory name for *request* (see module docstring)."""

    metadata = _metadata(request)
    for key in ("case_id", "case"):
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    if override.strip():
        return override.strip()
    prompt = request.get("prompt", "")
    if not isinstance(prompt, str):
        raise ReplayError("replay request prompt must be a string")
    return prompt_case_id(prompt)


def repetition_for(request: Mapping[str, Any]) -> int:
    """Resolve the repetition number, tolerating string values and absence."""

    value = _metadata(request).get("repetition")
    if isinstance(value, bool):
        return 1
    if isinstance(value, int):
        return value if value >= 1 else 1
    if isinstance(value, str) and value.strip().isdigit():
        return max(1, int(value.strip()))
    return 1


def find_recording(recordings: Path, case_id: str, repetition: int) -> Path | None:
    """Return the repetition directory, else the case-level fallback, else None."""

    if os.sep in case_id or (os.altsep and os.altsep in case_id) or case_id in {".", ".."}:
        raise ReplayError(f"replay case id must be a single directory name, not {case_id!r}")
    case_dir = recordings / case_id
    repetition_dir = case_dir / str(repetition)
    if repetition_dir.is_dir():
        return repetition_dir
    if case_dir.is_dir():
        return case_dir
    return None


def load_output(recording: Path) -> str:
    """Read ``output.txt``; an absent file replays as empty output, not an error."""

    output_file = recording / OUTPUT_FILE
    if not output_file.is_file():
        return ""
    return output_file.read_text(encoding="utf-8")


def load_usage(recording: Path) -> dict[str, float]:
    """Read ``usage.json`` if present, keeping only numeric fields."""

    usage_file = recording / USAGE_FILE
    if not usage_file.is_file():
        return {}
    try:
        payload = json.loads(usage_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ReplayError(f"{usage_file} is not valid JSON: {exc.msg}") from exc
    if not isinstance(payload, Mapping):
        raise ReplayError(f"{usage_file} must contain a JSON object")
    usage: dict[str, float] = {}
    for key, value in payload.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ReplayError(f"{usage_file} value for {key!r} must be a number")
        usage[str(key)] = float(value)
    return usage


def _within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def copy_artifacts(recording: Path, workspace: str) -> list[str]:
    """Copy the recording's ``artifacts/`` tree into the workspace.

    A recording is data on disk, so it is treated as untrusted with respect to
    where it writes: both the source (no symlink leaving the recording) and the
    destination (nothing resolving outside the workspace) are checked before a
    single byte is copied.  Replaying a recording must never be a way to write
    anywhere on the host.
    """

    source_root = recording / ARTIFACTS_DIR
    if not source_root.is_dir():
        return []
    if not workspace:
        return []
    root = Path(workspace).resolve()
    if not root.is_dir():
        raise ReplayError(f"replay workspace is not a directory: {workspace}")
    source_root = source_root.resolve()
    copied: list[str] = []
    for source in sorted(source_root.rglob("*")):
        relative = source.relative_to(source_root)
        if any(part == ".." for part in relative.parts):
            raise ReplayError(f"recording path escapes the workspace: {relative.as_posix()}")
        if source.is_symlink():
            target = Path(os.path.realpath(source))
            if not _within(target, source_root):
                raise ReplayError(
                    f"recording {recording} contains a symlink leaving the recording: {relative.as_posix()}"
                )
        destination = root / relative
        resolved = Path(os.path.realpath(destination))
        if not _within(resolved, root):
            raise ReplayError(
                f"recording {recording} would write outside the workspace: {relative.as_posix()}"
            )
        if source.is_dir():
            destination.mkdir(parents=True, exist_ok=True)
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        copied.append(relative.as_posix())
    return copied


def recordings_root(recordings: str | Path, request: Mapping[str, Any]) -> Path:
    """Resolve ``--recordings`` against the skill root when it is relative."""

    root = Path(recordings)
    if root.is_absolute():
        return root
    skill_root = request.get("skill_root")
    if isinstance(skill_root, str) and skill_root:
        return Path(skill_root) / root
    return root


def replay(
    request: Mapping[str, Any],
    recordings: str | Path,
    *,
    case: str = "",
    strict: bool = False,
) -> Replay:
    """Reproduce one recorded run into the request's workspace."""

    root = recordings_root(recordings, request)
    case_id = case_id_for(request, override=case)
    repetition = repetition_for(request)
    if not root.is_dir():
        if strict:
            raise ReplayError(f"replay recordings directory not found: {root}")
        return Replay(case_id=case_id, repetition=repetition)
    recording = find_recording(root, case_id, repetition)
    if recording is None:
        if strict:
            raise ReplayError(f"no recording for case {case_id!r} repetition {repetition} under {root}")
        return Replay(case_id=case_id, repetition=repetition)
    workspace = request.get("workspace")
    workspace = workspace if isinstance(workspace, str) else ""
    return Replay(
        case_id=case_id,
        repetition=repetition,
        recording=recording,
        output=load_output(recording),
        usage=load_usage(recording),
        artifacts=copy_artifacts(recording, workspace),
    )


def _request() -> Mapping[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        raise ReplayError("replay adapter received no request")
    lines = [line for line in raw.splitlines() if line.strip()]
    if len(lines) != 1:
        raise ReplayError("replay adapter expects exactly one JSON request")
    value = json.loads(lines[0])
    if not isinstance(value, Mapping):
        raise ReplayError("replay adapter request must be a JSON object")
    return value


def emit(result: Replay, recordings: str | Path) -> None:
    """Write the protocol events for a replayed (or absent) recording."""

    if result.replayed:
        trace = {
            "type": "trace",
            "name": "replay.recording",
            "attributes": {
                "case_id": result.case_id,
                "repetition": result.repetition,
                "recording": str(result.recording),
            },
        }
    else:
        trace = {
            "type": "trace",
            "name": "replay.missing",
            "attributes": {
                "case_id": result.case_id,
                "repetition": result.repetition,
                "recordings": str(recordings),
            },
        }
    print(json.dumps(trace, sort_keys=True))
    for name in result.artifacts:
        print(json.dumps({"type": "artifact", "path": name}, sort_keys=True))
    print(
        json.dumps(
            {
                "type": "result",
                "output": result.output,
                "metrics": {"replayed": 1.0 if result.replayed else 0.0},
                "usage": result.usage,
            },
            sort_keys=True,
        )
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stika harness adapter that replays recorded runs")
    parser.add_argument("--recordings", required=True, help="Directory holding recorded runs")
    parser.add_argument("--case", default="", help="Case id to use when the request carries no case metadata")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Treat a missing recording as a harness error instead of an empty replayed=0 run",
    )
    args = parser.parse_args(argv)
    try:
        request = _request()
        result = replay(request, args.recordings, case=args.case, strict=args.strict)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"replay adapter error: {exc}", file=sys.stderr)
        return 2
    emit(result, args.recordings)
    if not result.replayed:
        print(
            f"replay adapter: no recording for case {result.case_id!r} repetition {result.repetition}"
            f" under {args.recordings}; replayed=0",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
