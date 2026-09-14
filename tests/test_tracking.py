import importlib.util

import pytest

from stika.harness import HarnessExecution
from stika.models import HarnessResult
from stika.tracking import LocalTrackingStore, MLflowTrackingStore, TrackingError, create_tracking_store, log_harness_execution


def _execution() -> HarnessExecution:
    return HarnessExecution(HarnessResult("answer", metrics={"score": 1.0}), ("fixture",))


def test_local_tracking_persists_run_and_artifacts(tmp_path):
    store = LocalTrackingStore(tmp_path / "state")
    with store.start_run(experiment="demo", run_name="trial") as run:
        log_harness_execution(run, _execution(), params={"commit": "abc"})
        run_id = run.run_id
    run_dir = tmp_path / "state" / "runs" / run_id
    assert (run_dir / "meta.json").is_file()
    assert (run_dir / "artifacts" / "output.txt").read_text() == "answer"
    events = (run_dir / "events.jsonl").read_text()
    assert '"commit":"abc"' in events
    assert '"status":"FINISHED"' in events


def test_local_tracking_marks_failed_runs(tmp_path):
    store = LocalTrackingStore(tmp_path)
    with pytest.raises(RuntimeError):
        with store.start_run() as run:
            run_id = run.run_id
            raise RuntimeError("boom")
    events = (tmp_path / "runs" / run_id / "events.jsonl").read_text()
    assert '"status":"FAILED"' in events


def test_create_tracking_store_defaults_to_local(tmp_path):
    store = create_tracking_store(local_root=tmp_path)
    assert isinstance(store, LocalTrackingStore)


def test_local_backend_requires_root():
    with pytest.raises(TrackingError):
        create_tracking_store(backend="local")


def test_unknown_backend_is_rejected(tmp_path):
    with pytest.raises(TrackingError):
        create_tracking_store(local_root=tmp_path, backend="sqlite")  # type: ignore[arg-type]


def test_mlflow_backend_does_not_fall_back(tmp_path, monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "mlflow" or name.startswith("mlflow."):
            raise ImportError("no mlflow")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(TrackingError, match="MLflow is not installed"):
        create_tracking_store(local_root=tmp_path, backend="mlflow")


@pytest.mark.skipif(importlib.util.find_spec("mlflow") is None, reason="mlflow not installed")
def test_mlflow_backend_finishes_run(tmp_path):
    import mlflow

    store = create_tracking_store(tracking_uri=f"sqlite:///{tmp_path / 'mlflow.db'}", backend="mlflow")
    assert isinstance(store, MLflowTrackingStore)
    with store.start_run(experiment="demo", run_name="trial") as run:
        log_harness_execution(run, _execution(), params={"commit": "abc"})
        run_id = run.run_id
    finished = mlflow.get_run(run_id)
    assert finished.info.status == "FINISHED"
    assert finished.data.params["commit"] == "abc"
    assert finished.data.metrics["score"] == 1.0
