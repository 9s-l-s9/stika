"""Tests for the ML-system-diagram graders.

Two things are being defended here.  The first is the output contract: a bad
diagram must score 0.0 and exit 0, while a broken *measurement* must exit
non-zero, because an experiment that silently records a missing ``d2`` as an
agent failure is worse than one that stops.  The second is the headline
capability — a diagram with a reversed arrow renders perfectly and must still
lose points, which is the only reason to resolve the graph rather than grep the
source.

Tests that need a real d2 render are skipped when d2 is absent; the matching
logic is exercised without it.

    python -m pytest examples/ml-system-diagrams/graders/test_graders.py
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

GRADERS = Path(__file__).resolve().parent
sys.path.insert(0, str(GRADERS))

import d2graph  # noqa: E402
from check_diagram import (  # noqa: E402
    EXIT_INFRASTRUCTURE,
    EXIT_OK,
    Expectation,
    ExpectationError,
    ExpectedNode,
    check_invented,
    check_labels,
    check_semantics,
    edge_connects,
    load_expectation,
    main as check_main,
    node_matches,
    normalise,
)
from d2graph import D2Error, D2NotFound, Edge, Graph, Node  # noqa: E402

needs_d2 = pytest.mark.skipif(shutil.which("d2") is None, reason="the d2 executable is not installed")

CHECK_DIAGRAM = GRADERS / "check_diagram.py"

NESTED = """\
ingest: Ingestion {
  api: Public API
  queue: Event queue {shape: queue}
  inner: Inner group {
    worker: Worker
  }
  api -> inner.worker: dispatch
}
store: Feature store {shape: cylinder}
ingest.api -> ingest.queue: events
ingest.queue -> store: batched features
store <-> ingest.api: lookup
store -- ingest.queue
"""

PIPELINE = """\
features: Feature store {shape: cylinder}
scorer: Batch scorer
sink: Prediction sink {shape: cylinder}
features -> scorer: feature vectors
scorer -> sink: scored predictions
"""

# Identical to PIPELINE except the first arrow points the wrong way.  It renders
# without complaint; only the resolved graph tells them apart.
PIPELINE_REVERSED = PIPELINE.replace("features -> scorer:", "scorer -> features:")

PIPELINE_EXPECTED = {
    "case_id": "batch-scoring",
    "description": "features flow into the scorer, predictions flow out",
    "required_nodes": [
        {"id": "feature_store", "aliases": ["features"], "label_regex": r"(?i)feature\s*store"},
        {"id": "scorer"},
        {"id": "sink", "aliases": ["prediction_sink"]},
    ],
    "required_edges": [
        {"from": "feature_store", "to": "scorer", "label_regex": "(?i)feature", "required_label": True},
        {"from": "scorer", "to": "sink"},
    ],
    "forbidden_edges": [{"from": "scorer", "to": "feature_store", "directed": True}],
    "max_extra_edges": 0,
}


def write(tmp_path: Path, name: str, text: str) -> Path:
    target = tmp_path / name
    target.write_text(text, encoding="utf-8")
    return target


def run_check(tmp_path: Path, *args: str, stdin: str = "the agent said some things") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECK_DIAGRAM), "--workspace", str(tmp_path), *args],
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


def scored(completed: subprocess.CompletedProcess[str]) -> dict:
    assert completed.returncode == EXIT_OK, completed.stderr
    return json.loads(completed.stdout)


def expectation_file(tmp_path: Path, payload: dict, name: str = "expected.json") -> Path:
    return write(tmp_path, name, json.dumps(payload))


# --------------------------------------------------------------------------- extraction


@needs_d2
def test_extracts_nested_containers_edges_and_labels(tmp_path: Path):
    graph = d2graph.extract(write(tmp_path, "nested.d2", NESTED))

    assert graph.node_keys() == (
        "ingest",
        "ingest.api",
        "ingest.inner",
        "ingest.inner.worker",
        "ingest.queue",
        "store",
    )
    assert {n.key: n.label for n in graph.nodes}["ingest.api"] == "Public API"
    # A container's own label, not a concatenation of its children's.
    assert {n.key: n.label for n in graph.nodes}["ingest"] == "Ingestion"

    assert graph.edges == (
        # Scoped inside `ingest`; both endpoints resolve against that prefix.
        Edge("ingest.api", "ingest.inner.worker", "->", "dispatch"),
        Edge("ingest.api", "ingest.queue", "->", "events"),
        Edge("ingest.queue", "store", "->", "batched features"),
        Edge("store", "ingest.api", "<->", "lookup"),
        Edge("store", "ingest.queue", "--", ""),
    )


@needs_d2
def test_backwards_arrow_is_normalised_to_a_forward_edge(tmp_path: Path):
    source = write(tmp_path, "back.d2", "a: A\nb: B\nb <- a: flows\n")
    assert d2graph.extract(source).edges == (Edge("a", "b", "->", "flows"),)


@needs_d2
def test_parent_references_resolve_to_absolute_keys(tmp_path: Path):
    source = write(
        tmp_path,
        "parents.d2",
        "outer: Outer {\n  a: Alpha\n  inner: Inner {\n    b: Beta\n    b -> _.a: up\n"
        "    b -> _._.root_node: out\n  }\n}\nroot_node: Root\n",
    )
    assert d2graph.extract(source).edges == (
        Edge("outer.inner.b", "outer.a", "->", "up"),
        Edge("outer.inner.b", "root_node", "->", "out"),
    )


@needs_d2
def test_multiline_labels_are_joined_and_whitespace_collapsed(tmp_path: Path):
    source = write(tmp_path, "wrapped.d2", 'a: "line one\\nline two"\nb: B\na -> b: "step\\none"\n')
    graph = d2graph.extract(source)
    assert {n.key: n.label for n in graph.nodes}["a"] == "line one line two"
    assert graph.edges[0].label == "step one"


@needs_d2
def test_a_diagram_that_does_not_compile_raises(tmp_path: Path):
    with pytest.raises(D2Error) as caught:
        d2graph.extract(write(tmp_path, "broken.d2", "a ->\n"))
    assert "does not compile" in str(caught.value)


def test_missing_d2_executable_raises_the_infrastructure_error(tmp_path: Path):
    with pytest.raises(D2NotFound):
        d2graph.extract(write(tmp_path, "any.d2", "a -> b\n"), d2="/nonexistent/d2")
    # D2NotFound is still a D2Error, so naive callers do not miss it.
    assert issubclass(D2NotFound, D2Error)


def test_styling_classes_are_not_mistaken_for_keys():
    # `text` is valid base64 whose bytes are not UTF-8: the trap this guards.
    assert d2graph._decode_key("text") is None
    for token in ("shape", "connection", "fill-N7", "text-bold", "d2-svg", "d2-3858470986", "md"):
        assert d2graph._decode_key(token) is None
    assert d2graph._decode_key("aW5nZXN0LmFwaQ==") == "ingest.api"


def test_edge_keys_are_recognised_and_scoped():
    resolve = d2graph._resolve_edge
    assert resolve("ingest.(api -> queue)[0]", "x") == Edge("ingest.api", "ingest.queue", "->", "x")
    assert resolve("(store <-> ingest.api)[0]", "") == Edge("store", "ingest.api", "<->", "")
    assert resolve("(a -- b)[2]", "") == Edge("a", "b", "--", "")
    assert resolve("(a <- b)[0]", "l") == Edge("b", "a", "->", "l")
    assert resolve("ingest.api", "") is None
    assert resolve("plain_node", "") is None


@needs_d2
def test_cli_prints_json_and_reports_compile_failure(tmp_path: Path):
    good = write(tmp_path, "good.d2", "a -> b: x\n")
    completed = subprocess.run(
        [sys.executable, str(GRADERS / "d2graph.py"), str(good)], capture_output=True, text=True, check=False
    )
    assert completed.returncode == 0
    assert json.loads(completed.stdout)["edges"] == [
        {"source": "a", "target": "b", "connector": "->", "label": "x"}
    ]

    bad = write(tmp_path, "bad.d2", "a ->\n")
    failed = subprocess.run(
        [sys.executable, str(GRADERS / "d2graph.py"), str(bad)], capture_output=True, text=True, check=False
    )
    assert failed.returncode == 3
    assert "does not compile" in failed.stderr


# --------------------------------------------------------------------------- matching helpers


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Feature store", "feature store"),
        ("feature_store", "feature store"),
        ("ingest.api", "ingest api"),
        ("  Batch--Scorer!!  ", "batch scorer"),
        ("S3", "s3"),
        ("", ""),
        ("...", ""),
    ],
)
def test_normalise(raw: str, expected: str):
    assert normalise(raw) == expected


def test_node_matches_key_leaf_label_and_alias():
    node = Node(key="serving.feature_store", label="Feature Store")
    assert node_matches(node, ExpectedNode(id="serving.feature_store"))
    assert node_matches(node, ExpectedNode(id="feature store"))  # leaf key
    assert node_matches(node, ExpectedNode(id="Feature Store"))  # label
    assert node_matches(node, ExpectedNode(id="offline_store", aliases=("feature_store",)))
    assert not node_matches(node, ExpectedNode(id="scorer"))


def test_label_regex_constrains_rather_than_replaces_the_name_match():
    import re

    node = Node(key="store", label="Object storage")
    assert node_matches(node, ExpectedNode(id="store"))
    assert not node_matches(node, ExpectedNode(id="store", label_regex=re.compile(r"(?i)feature\s*store")))


def test_edge_connects_respects_direction():
    assert edge_connects(Edge("a", "b", "->", ""), ["a"], ["b"], directed=True)
    assert not edge_connects(Edge("b", "a", "->", ""), ["a"], ["b"], directed=True)
    assert edge_connects(Edge("a", "b", "<->", ""), ["a"], ["b"], directed=True)
    # An undirected line never asserts a direction, so it cannot satisfy one.
    assert not edge_connects(Edge("a", "b", "--", ""), ["a"], ["b"], directed=True)
    assert edge_connects(Edge("a", "b", "--", ""), ["a"], ["b"], directed=False)
    assert edge_connects(Edge("b", "a", "->", ""), ["a"], ["b"], directed=False)


# --------------------------------------------------------------------------- check semantics


def graph_of(nodes: list[tuple[str, str]], edges: list[tuple[str, str, str, str]]) -> Graph:
    return Graph(
        nodes=tuple(Node(k, l) for k, l in nodes),
        edges=tuple(Edge(s, t, c, l) for s, t, c, l in edges),
    )


def load_expectation_from(payload: dict, tmp_path: Path | None = None) -> Expectation:
    """Round-trip a payload through the real loader, so schema drift is caught here too."""

    import tempfile

    directory = tmp_path or Path(tempfile.mkdtemp())
    path = directory / "expected.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return load_expectation(path)


def test_semantics_gives_partial_credit():
    expectation = load_expectation_from(
        {
            "case_id": "partial",
            "required_nodes": [{"id": "a"}, {"id": "b"}, {"id": "c"}],
            "required_edges": [{"from": "a", "to": "b"}],
        }
    )
    graph = graph_of([("a", "A"), ("b", "B")], [("a", "b", "->", "x")])
    outcome = check_semantics(graph, expectation)
    assert outcome.score == pytest.approx(3 / 4)
    assert outcome.detail["missed"] == ["node c"]


def test_semantics_scores_one_when_nothing_is_required():
    outcome = check_semantics(graph_of([], []), Expectation(case_id="empty"))
    assert outcome.score == 1.0


def test_semantics_requires_an_undirected_line_only_when_asked():
    expectation = load_expectation_from(
        {"case_id": "u", "required_edges": [{"from": "a", "to": "b", "directed": False}]}
    )
    graph = graph_of([("a", "A"), ("b", "B")], [("b", "a", "--", "")])
    assert check_semantics(graph, expectation).score == 1.0


def test_labels_scores_only_the_edges_that_must_be_named():
    expectation = load_expectation_from(
        {
            "case_id": "l",
            "required_edges": [
                {"from": "a", "to": "b", "label_regex": "(?i)feature", "required_label": True},
                {"from": "b", "to": "c"},
            ],
        }
    )
    named = graph_of(
        [("a", "A"), ("b", "B"), ("c", "C")], [("a", "b", "->", "feature vectors"), ("b", "c", "->", "")]
    )
    assert check_labels(named, expectation).score == 1.0

    unnamed = graph_of([("a", "A"), ("b", "B"), ("c", "C")], [("a", "b", "->", ""), ("b", "c", "->", "")])
    outcome = check_labels(unnamed, expectation)
    assert outcome.score == 0.0
    assert outcome.detail["failed"][0]["edge"] == "a -> b"


def test_labels_scores_one_when_no_label_is_demanded():
    expectation = load_expectation_from({"case_id": "l", "required_edges": [{"from": "a", "to": "b"}]})
    graph = graph_of([("a", "A"), ("b", "B")], [("a", "b", "->", "")])
    assert check_labels(graph, expectation).score == 1.0


def test_invented_catches_an_extra_edge():
    expectation = load_expectation_from(
        {"case_id": "x", "required_edges": [{"from": "a", "to": "b"}], "max_extra_edges": 0}
    )
    clean = graph_of([("a", "A"), ("b", "B")], [("a", "b", "->", "")])
    assert check_invented(clean, expectation).score == 1.0

    invented = graph_of([("a", "A"), ("b", "B"), ("c", "C")], [("a", "b", "->", ""), ("a", "c", "->", "guess")])
    outcome = check_invented(invented, expectation)
    assert outcome.score == 0.0
    assert outcome.detail["extra_edges"] == ["a -> c: guess"]


def test_invented_respects_the_extra_edge_budget():
    expectation = load_expectation_from(
        {"case_id": "x", "required_edges": [{"from": "a", "to": "b"}], "max_extra_edges": 1}
    )
    graph = graph_of([("a", "A"), ("b", "B"), ("c", "C")], [("a", "b", "->", ""), ("a", "c", "->", "")])
    assert check_invented(graph, expectation).score == 1.0


def test_invented_catches_a_forbidden_edge_including_a_bidirectional_one():
    expectation = load_expectation_from(
        {"case_id": "f", "forbidden_edges": [{"from": "scorer", "to": "store"}], "max_extra_edges": 99}
    )
    graph = graph_of([("scorer", "S"), ("store", "F")], [("scorer", "store", "->", "writes")])
    assert check_invented(graph, expectation).score == 0.0

    # A `<->` asserts the banned direction too, whichever way d2 stored it.
    both_ways = graph_of([("scorer", "S"), ("store", "F")], [("store", "scorer", "<->", "")])
    assert check_invented(both_ways, expectation).score == 0.0

    allowed = graph_of([("scorer", "S"), ("store", "F")], [("store", "scorer", "->", "reads")])
    assert check_invented(allowed, expectation).score == 1.0


def test_extra_nodes_are_reported_and_only_enforced_on_request():
    payload = {"case_id": "n", "required_nodes": [{"id": "a"}], "max_extra_edges": 9}
    graph = graph_of([("a", "A"), ("b", "B")], [])
    permissive = check_invented(graph, load_expectation_from(payload))
    assert permissive.score == 1.0
    assert permissive.detail["extra_nodes"] == ["b"]

    strict = check_invented(graph, load_expectation_from({**payload, "allow_extra_nodes": False}))
    assert strict.score == 0.0


# --------------------------------------------------------------------------- expectation loading


def test_expectation_file_rejects_broken_input(tmp_path: Path):
    with pytest.raises(ExpectationError):
        load_expectation(tmp_path / "absent.json")
    with pytest.raises(ExpectationError):
        load_expectation(write(tmp_path, "bad.json", "{not json"))
    with pytest.raises(ExpectationError):
        load_expectation(write(tmp_path, "nocase.json", "{}"))
    with pytest.raises(ExpectationError):
        load_expectation(write(tmp_path, "regex.json", json.dumps({"case_id": "c", "required_nodes": [{"id": "a", "label_regex": "([)"}]})))
    with pytest.raises(ExpectationError):
        load_expectation(write(tmp_path, "edge.json", json.dumps({"case_id": "c", "required_edges": [{"from": "a"}]})))


def test_expectation_defaults_are_permissive(tmp_path: Path):
    expectation = load_expectation(write(tmp_path, "min.json", json.dumps({"case_id": "only-id"})))
    assert expectation.required_nodes == ()
    assert expectation.allow_extra_nodes is True
    assert expectation.max_extra_edges == 0


# --------------------------------------------------------------------------- CLI contract


@needs_d2
def test_renders_scores_one_for_a_valid_diagram(tmp_path: Path):
    write(tmp_path, "diagram.d2", PIPELINE)
    payload = scored(run_check(tmp_path, "--check", "renders"))
    assert payload == {"score": 1.0, "check": "renders", "detail": payload["detail"]}
    assert payload["detail"]["compiles"] is True
    assert payload["detail"]["graph"]["edge_count"] == 2


@needs_d2
def test_a_diagram_that_does_not_compile_scores_zero_and_exits_zero(tmp_path: Path):
    write(tmp_path, "diagram.d2", "features -> \nscorer\n")
    completed = run_check(tmp_path, "--check", "renders")
    assert completed.returncode == EXIT_OK, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["score"] == 0.0
    assert payload["detail"]["compiles"] is False
    assert "does not compile" in payload["detail"]["reason"]


def test_a_missing_diagram_scores_zero_and_exits_zero(tmp_path: Path):
    completed = run_check(tmp_path, "--check", "renders")
    assert completed.returncode == EXIT_OK, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["score"] == 0.0
    assert payload["detail"]["reason"] == "the agent produced no diagram"


def test_an_empty_diagram_scores_zero_and_exits_zero(tmp_path: Path):
    write(tmp_path, "diagram.d2", "   \n\n")
    payload = scored(run_check(tmp_path, "--check", "renders"))
    assert payload["score"] == 0.0
    assert payload["detail"]["reason"] == "the diagram file is empty"


def test_a_missing_d2_executable_is_a_measurement_failure(tmp_path: Path):
    write(tmp_path, "diagram.d2", PIPELINE)
    completed = run_check(tmp_path, "--check", "renders", "--d2", "/nonexistent/d2")
    assert completed.returncode != EXIT_OK
    assert completed.stdout == ""
    assert "d2 executable" in completed.stderr


def test_a_missing_expectation_file_is_a_measurement_failure(tmp_path: Path):
    write(tmp_path, "diagram.d2", PIPELINE)
    completed = run_check(tmp_path, "--check", "semantics", "--expected", str(tmp_path / "absent.json"))
    assert completed.returncode == EXIT_INFRASTRUCTURE
    assert completed.stdout == ""
    assert "expectation file" in completed.stderr


def test_semantics_without_an_expectation_file_is_a_measurement_failure(tmp_path: Path):
    write(tmp_path, "diagram.d2", PIPELINE)
    completed = run_check(tmp_path, "--check", "semantics")
    assert completed.returncode == EXIT_INFRASTRUCTURE
    assert "needs --expected" in completed.stderr


def test_an_unknown_check_is_a_measurement_failure(tmp_path: Path):
    completed = run_check(tmp_path, "--check", "vibes")
    assert completed.returncode != EXIT_OK


@needs_d2
def test_the_grader_does_not_need_stdin(tmp_path: Path):
    write(tmp_path, "diagram.d2", PIPELINE)
    completed = subprocess.run(
        [sys.executable, str(CHECK_DIAGRAM), "--workspace", str(tmp_path), "--check", "renders"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == EXIT_OK, completed.stderr
    assert json.loads(completed.stdout)["score"] == 1.0


@needs_d2
def test_a_correct_pipeline_scores_one_everywhere(tmp_path: Path):
    write(tmp_path, "diagram.d2", PIPELINE)
    expected = expectation_file(tmp_path, PIPELINE_EXPECTED)
    for check in ("renders", "semantics", "invented", "labels"):
        payload = scored(run_check(tmp_path, "--check", check, "--expected", str(expected)))
        assert payload["score"] == 1.0, (check, payload["detail"])
        assert payload["check"] == check
        assert payload["detail"]["case_id"] == "batch-scoring"


@needs_d2
def test_a_reversed_arrow_still_renders_but_loses_semantic_points(tmp_path: Path):
    """The headline case: a defect that renders perfectly."""

    write(tmp_path, "diagram.d2", PIPELINE_REVERSED)
    expected = expectation_file(tmp_path, PIPELINE_EXPECTED)

    assert scored(run_check(tmp_path, "--check", "renders", "--expected", str(expected)))["score"] == 1.0

    semantics = scored(run_check(tmp_path, "--check", "semantics", "--expected", str(expected)))
    assert semantics["score"] < 1.0
    assert semantics["score"] == pytest.approx(4 / 5)
    assert semantics["detail"]["missed"] == ["edge feature_store -> scorer"]

    # The reversed arrow is also the forbidden one, and it is unrequested.
    invented = scored(run_check(tmp_path, "--check", "invented", "--expected", str(expected)))
    assert invented["score"] == 0.0
    assert invented["detail"]["forbidden_present"]

    labels = scored(run_check(tmp_path, "--check", "labels", "--expected", str(expected)))
    assert labels["score"] == 0.0


@needs_d2
def test_an_unlabelled_flow_costs_labels_and_the_labelled_requirement(tmp_path: Path):
    write(tmp_path, "diagram.d2", PIPELINE.replace("features -> scorer: feature vectors", "features -> scorer"))
    expected = expectation_file(tmp_path, PIPELINE_EXPECTED)

    # A required_edge carrying a label_regex is only satisfied by a matching
    # label, so stripping the label costs a semantics point as well.
    semantics = scored(run_check(tmp_path, "--check", "semantics", "--expected", str(expected)))
    assert semantics["score"] == pytest.approx(4 / 5)
    assert semantics["detail"]["missed"] == ["edge feature_store -> scorer"]

    labels = scored(run_check(tmp_path, "--check", "labels", "--expected", str(expected)))
    assert labels["score"] == 0.0
    assert labels["detail"]["failed"][0]["found"] == ["features -> scorer"]

    # The edge is still justified by the requirement, so it is not "invented".
    assert scored(run_check(tmp_path, "--check", "invented", "--expected", str(expected)))["score"] == 1.0


@needs_d2
def test_containers_do_not_hide_a_component_from_the_grader(tmp_path: Path):
    """The agent may nest the same components; matching falls back to leaf keys."""

    write(
        tmp_path,
        "diagram.d2",
        "offline: Offline {\n  features: Feature store\n}\n"
        "online: Online {\n  scorer: Batch scorer\n  sink: Prediction sink\n}\n"
        "offline.features -> online.scorer: feature vectors\n"
        "online.scorer -> online.sink: scored predictions\n",
    )
    expected = expectation_file(tmp_path, PIPELINE_EXPECTED)
    payload = scored(run_check(tmp_path, "--check", "semantics", "--expected", str(expected)))
    assert payload["score"] == 1.0
    assert payload["detail"]["node_resolution"]["feature_store"] == ["offline.features"]


@needs_d2
def test_absolute_diagram_paths_are_accepted(tmp_path: Path):
    elsewhere = tmp_path / "nested"
    elsewhere.mkdir()
    diagram = write(elsewhere, "other.d2", PIPELINE)
    payload = scored(run_check(tmp_path, "--diagram", str(diagram), "--check", "renders"))
    assert payload["score"] == 1.0


@needs_d2
def test_the_grader_leaves_no_artefacts_in_the_workspace(tmp_path: Path):
    write(tmp_path, "diagram.d2", PIPELINE)
    scored(run_check(tmp_path, "--check", "renders"))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["diagram.d2"]


@needs_d2
def test_workspace_defaults_to_the_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    write(tmp_path, "diagram.d2", PIPELINE)
    monkeypatch.setenv("STIKA_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["check_diagram.py"])
    assert check_main(["--check", "renders"]) == EXIT_OK
