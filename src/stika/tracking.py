"""Tracking backends for local runs and optional MLflow integration."""

from __future__ import annotations

import shutil
import uuid
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Mapping, Protocol

from .errors import StikaError
from .harness import HarnessExecution
from .util import stable_json


class TrackingError(StikaError):
    """A tracking backend could not persist or retrieve a run."""


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    return str(value)


@dataclass(frozen=True)
class RunInfo:
    run_id: str
    experiment: str = "default"
    run_name: str | None = None
    started_at: str = ""


class TrackingBackend(Protocol):
    def start_run(
        self,
        *,
        experiment: str = "default",
        run_name: str | None = None,
        tags: Mapping[str, str] | None = None,
    ) -> "TrackingRun": ...


class TrackingRun(AbstractContextManager["TrackingRun"]):
    """Backend-neutral run handle.

    Run status strings follow MLflow's vocabulary (``FINISHED``/``FAILED``) on
    every backend so local event logs and MLflow runs read the same.  The handle intentionally exposes only primitive logging operations.  This
    means evaluation and harness code does not depend on MLflow's active-run
    global state.
    """

    def __init__(self, backend: Any, info: RunInfo) -> None:
        self.backend = backend
        self.info = info
        self.run_id = info.run_id
        self._closed = False

    def __enter__(self) -> "TrackingRun":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.end(status="FAILED" if exc_type else "FINISHED")

    def log_params(self, params: Mapping[str, Any]) -> None:
        self.backend.log_params(self.run_id, params)

    def log_metrics(self, metrics: Mapping[str, float], *, step: int | None = None) -> None:
        self.backend.log_metrics(self.run_id, metrics, step=step)

    def log_text(self, text: str, artifact_file: str = "output.txt") -> None:
        self.backend.log_text(self.run_id, text, artifact_file)

    def log_artifact(self, path: Path, artifact_path: str | None = None) -> None:
        self.backend.log_artifact(self.run_id, path, artifact_path)

    def set_tag(self, key: str, value: str) -> None:
        self.backend.set_tag(self.run_id, key, value)

    def end(self, *, status: str = "FINISHED") -> None:
        if not self._closed:
            self.backend.end_run(self.run_id, status=status)
            self._closed = True


class LocalTrackingStore:
    """Small dependency-free tracker stored in a Git-local state directory.

    Files are append-only event records plus copied artifacts, which makes the
    backend useful even when MLflow is unavailable.  The directory should be
    ignored by Git (the CLI stores it under the repository's Git common
    directory, normally ``.git/stika``).
    """

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self.runs = self.root / "runs"
        self.runs.mkdir(parents=True, exist_ok=True)

    def _run_dir(self, run_id: str) -> Path:
        return self.runs / run_id

    def _append(self, run_id: str, kind: str, payload: Mapping[str, Any]) -> None:
        path = self._run_dir(run_id) / "events.jsonl"
        try:
            with path.open("a", encoding="utf-8") as stream:
                stream.write(stable_json({"type": kind, "time": _timestamp(), **_json_safe(dict(payload))}) + "\n")
        except OSError as exc:
            raise TrackingError(f"Could not write run {run_id}: {exc}") from exc

    def start_run(
        self,
        *,
        experiment: str = "default",
        run_name: str | None = None,
        tags: Mapping[str, str] | None = None,
    ) -> TrackingRun:
        run_id = uuid.uuid4().hex
        run_dir = self._run_dir(run_id)
        try:
            (run_dir / "artifacts").mkdir(parents=True, exist_ok=False)
            info = RunInfo(run_id, experiment, run_name, _timestamp())
            (run_dir / "meta.json").write_text(
                stable_json({"run_id": run_id, "experiment": experiment, "run_name": run_name, "started_at": info.started_at}, indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            raise TrackingError(f"Could not create tracking run: {exc}") from exc
        run = TrackingRun(self, info)
        if tags:
            self._append(run_id, "tags", tags)
        return run

    def log_params(self, run_id: str, params: Mapping[str, Any]) -> None:
        self._append(run_id, "params", params)

    def log_metrics(self, run_id: str, metrics: Mapping[str, float], *, step: int | None = None) -> None:
        self._append(run_id, "metrics", {"values": dict(metrics), "step": step})

    def set_tag(self, run_id: str, key: str, value: str) -> None:
        self._append(run_id, "tags", {key: value})

    def log_text(self, run_id: str, text: str, artifact_file: str = "output.txt") -> None:
        destination = self._artifact_destination(run_id, artifact_file)
        try:
            destination.write_text(text, encoding="utf-8")
        except OSError as exc:
            raise TrackingError(f"Could not write artifact {artifact_file}: {exc}") from exc
        self._append(run_id, "artifact", {"path": str(destination.relative_to(self._run_dir(run_id)))})

    def _artifact_destination(self, run_id: str, artifact_path: str) -> Path:
        relative = Path(artifact_path)
        if relative.is_absolute() or ".." in relative.parts:
            raise TrackingError("Artifact path must be relative to the run artifact directory")
        destination = self._run_dir(run_id) / "artifacts" / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        return destination

    def log_artifact(self, run_id: str, path: Path, artifact_path: str | None = None) -> None:
        source = Path(path)
        if not source.is_file():
            raise TrackingError(f"Artifact does not exist or is not a file: {source}")
        destination = self._artifact_destination(run_id, artifact_path or source.name)
        try:
            shutil.copy2(source, destination)
        except OSError as exc:
            raise TrackingError(f"Could not copy artifact {source}: {exc}") from exc
        self._append(run_id, "artifact", {"source": str(source), "path": str(destination.relative_to(self._run_dir(run_id)))})

    def log_execution(self, run: TrackingRun, execution: HarnessExecution, *, params: Mapping[str, Any] | None = None) -> None:
        """Persist standard provenance and output fields for one harness run."""

        if params:
            run.log_params(params)
        run.log_metrics({**execution.result.metrics, **{f"usage.{key}": value for key, value in execution.result.usage.items()}})
        run.log_text(execution.result.output)
        if execution.result.traces:
            run.log_text(stable_json(execution.result.traces, indent=2), "traces.json")
        if execution.result.artifacts:
            run.log_text(stable_json(execution.result.artifacts, indent=2), "artifacts.json")
        run.set_tag("returncode", str(execution.returncode))
        run.set_tag("duration_seconds", str(execution.duration_seconds))
        if execution.stderr:
            run.log_text(execution.stderr, "stderr.txt")

    def end_run(self, run_id: str, *, status: str = "FINISHED") -> None:
        self._append(run_id, "end", {"status": status})


class MLflowTrackingStore:
    """MLflow-backed implementation loaded lazily at construction time."""

    def __init__(self, tracking_uri: str | Path | None = None) -> None:
        try:
            import mlflow  # type: ignore
        except ImportError as exc:
            raise TrackingError("MLflow is not installed; install the 'stika[mlflow]' extra or use the local backend") from exc
        self.mlflow = mlflow
        if tracking_uri is not None:
            mlflow.set_tracking_uri(str(tracking_uri))

    def start_run(
        self,
        *,
        experiment: str = "default",
        run_name: str | None = None,
        tags: Mapping[str, str] | None = None,
    ) -> TrackingRun:
        try:
            self.mlflow.set_experiment(experiment)
            active = self.mlflow.start_run(run_name=run_name, tags=dict(tags or {}))
            run_id = active.info.run_id
        except Exception as exc:  # MLflow exposes backend-specific exceptions.
            raise TrackingError(f"Could not start MLflow run: {exc}") from exc
        return TrackingRun(self, RunInfo(run_id, experiment, run_name, _timestamp()))

    def log_params(self, run_id: str, params: Mapping[str, Any]) -> None:
        self.mlflow.log_params({str(k): str(v) for k, v in params.items()})

    def log_metrics(self, run_id: str, metrics: Mapping[str, float], *, step: int | None = None) -> None:
        values = {str(k): float(v) for k, v in metrics.items()}
        self.mlflow.log_metrics(values, step=step or 0)

    def set_tag(self, run_id: str, key: str, value: str) -> None:
        self.mlflow.set_tag(key, value)

    def log_text(self, run_id: str, text: str, artifact_file: str = "output.txt") -> None:
        self.mlflow.log_text(text, artifact_file)

    def log_artifact(self, run_id: str, path: Path, artifact_path: str | None = None) -> None:
        self.mlflow.log_artifact(str(path), artifact_path=artifact_path)

    def end_run(self, run_id: str, *, status: str = "FINISHED") -> None:
        # MLflow tracks the active run in-process; unlike logging calls,
        # end_run does not accept a run_id argument in supported releases.
        self.mlflow.end_run(status=status)

    def log_execution(self, run: TrackingRun, execution: HarnessExecution, *, params: Mapping[str, Any] | None = None) -> None:
        if params:
            run.log_params(params)
        run.log_metrics({**execution.result.metrics, **{f"usage.{key}": value for key, value in execution.result.usage.items()}})
        run.log_text(execution.result.output)
        if execution.result.traces:
            run.log_text(stable_json(execution.result.traces, indent=2), "traces.json")
        if execution.result.artifacts:
            run.log_text(stable_json(execution.result.artifacts, indent=2), "artifacts.json")
        run.set_tag("returncode", str(execution.returncode))
        run.set_tag("duration_seconds", str(execution.duration_seconds))
        if execution.stderr:
            run.log_text(execution.stderr, "stderr.txt")


def create_tracking_store(
    *,
    local_root: Path | str | None = None,
    tracking_uri: str | None = None,
    backend: Literal["local", "mlflow"] = "local",
) -> LocalTrackingStore | MLflowTrackingStore:
    """Create the requested tracking backend.

    ``backend="mlflow"`` raises TrackingError when MLflow is not installed;
    there is no silent fallback to the local store.
    """

    if backend == "mlflow":
        return MLflowTrackingStore(tracking_uri)
    if backend == "local":
        if local_root is None:
            raise TrackingError("local_root is required for the local tracking backend")
        return LocalTrackingStore(local_root)
    raise TrackingError(f"Unknown tracking backend: {backend!r} (expected 'local' or 'mlflow')")


def log_harness_execution(
    run: TrackingRun,
    execution: HarnessExecution,
    *,
    params: Mapping[str, Any] | None = None,
) -> None:
    """Backend-neutral convenience helper for standard harness fields."""

    run.backend.log_execution(run, execution, params=params)
