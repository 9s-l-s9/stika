"""Score a ``diagram.d2`` an agent produced against a declared expectation.

The point of this grader is to separate three outcomes that are easy to
conflate and expensive to confuse:

*task failure*          the diagram is missing, empty, or does not compile, or
                        it compiles but says the wrong thing.  Score 0.0 and
                        **exit 0** — the measurement worked, the agent did not.
*measurement failure*   d2 is not installed, the expectation file is missing or
                        malformed, the arguments are wrong.  **Exit non-zero**
                        so the harness discards the run instead of publishing a
                        zero that looks like a skill regression.
*success*               one JSON object on stdout, exit 0.

The headline capability is that ``semantics`` grades *direction*.  A diagram
whose arrow points from the scorer back into the feature store renders exactly
as prettily as the correct one; only a resolved graph comparison notices, which
is why :mod:`d2graph` makes d2 do the parsing.

Four checks share the same extraction so a suite can attribute a regression:

``renders``     does it compile at all?
``semantics``   what fraction of the required nodes and edges are present?
``invented``    did it add flows nobody asked for, or a forbidden one?
``labels``      are the flows that must be named actually named?

Expectation files are v1 of a deliberately small schema; see ``EXPECTED_SCHEMA``
below.  Everything but ``case_id`` is optional, so a case can start by only
requiring that the diagram compiles and tighten later.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

from d2graph import D2Error, D2NotFound, Edge, Graph, Node, extract  # noqa: E402

CHECKS = ("renders", "semantics", "invented", "labels")

EXIT_OK = 0
EXIT_INFRASTRUCTURE = 2

EXPECTED_SCHEMA = """\
{
  "case_id": "batch-scoring",
  "description": "free text, ignored by the grader",
  "required_nodes": [
    {"id": "feature_store", "aliases": ["features"], "label_regex": "(?i)feature\\\\s*store"}
  ],
  "required_edges": [
    {"from": "feature_store", "to": "scorer", "directed": true,
     "label_regex": "(?i)feature", "required_label": true}
  ],
  "forbidden_edges": [{"from": "scorer", "to": "feature_store", "directed": true}],
  "allow_extra_nodes": true,
  "max_extra_edges": 0
}"""


class ExpectationError(Exception):
    """The expectation file cannot be used: a measurement failure, not a diagram defect."""


# --------------------------------------------------------------------------- matching primitives


def normalise(text: str) -> str:
    """Fold a key or label to the form used for comparison.

    Diagram authors are free to write ``feature_store``, ``Feature Store`` or
    ``feature-store`` and mean the same box, so every run of non-alphanumeric
    characters collapses to a single space::

        "Feature store" -> "feature store"
        "feature_store" -> "feature store"
        "ingest.api"    -> "ingest api"
    """

    return re.sub(r"[^0-9a-z]+", " ", text.lower()).strip()


def _leaf(key: str) -> str:
    """The last dot-segment of a d2 key: ``ingest.api`` -> ``api``."""

    return key.rsplit(".", 1)[-1]


@dataclass(frozen=True)
class ExpectedNode:
    """One component the diagram must contain."""

    id: str
    aliases: tuple[str, ...] = ()
    label_regex: re.Pattern[str] | None = None

    @property
    def names(self) -> tuple[str, ...]:
        return (self.id, *self.aliases)

    def describe(self) -> str:
        return self.id


@dataclass(frozen=True)
class ExpectedEdge:
    """One data flow the diagram must (or must not) contain."""

    source: str
    target: str
    directed: bool = True
    label_regex: re.Pattern[str] | None = None
    required_label: bool = False

    def describe(self) -> str:
        arrow = "->" if self.directed else "--"
        return f"{self.source} {arrow} {self.target}"


@dataclass(frozen=True)
class Expectation:
    case_id: str
    description: str = ""
    required_nodes: tuple[ExpectedNode, ...] = ()
    required_edges: tuple[ExpectedEdge, ...] = ()
    forbidden_edges: tuple[ExpectedEdge, ...] = ()
    allow_extra_nodes: bool = True
    max_extra_edges: int = 0


def node_matches(node: Node, expected: ExpectedNode) -> bool:
    """Does this produced node stand for the expected component?

    A component may be named by its full key, by its leaf key (the agent is free
    to nest it in a container we did not prescribe), or by its rendered label.
    A ``label_regex`` is an additional constraint, never an alternative one: it
    stops ``store`` from matching a box the agent labelled "Object storage".
    """

    candidates = {normalise(node.key), normalise(_leaf(node.key)), normalise(node.label)}
    candidates.discard("")
    if not any(normalise(name) in candidates for name in expected.names):
        return False
    if expected.label_regex is not None and not expected.label_regex.search(node.label):
        return False
    return True


def matching_node_keys(graph: Graph, expected: ExpectedNode) -> tuple[str, ...]:
    return tuple(node.key for node in graph.nodes if node_matches(node, expected))


def edge_connects(edge: Edge, sources: Iterable[str], targets: Iterable[str], *, directed: bool) -> bool:
    """Does this produced edge join the two node sets with a compatible direction?

    ``<-`` never reaches here — :mod:`d2graph` rewrites it as a ``->`` with the
    endpoints swapped — so a directed requirement is satisfied by ``->`` or
    ``<->`` pointing the right way, and never by ``--``: an undirected line does
    not assert which way the data moves, which is the whole thing being graded.
    """

    sources, targets = set(sources), set(targets)
    forward = edge.source in sources and edge.target in targets
    backward = edge.source in targets and edge.target in sources
    if directed:
        return forward and edge.connector in {"->", "<->"}
    return forward or backward


def edge_witnesses(
    graph: Graph, expected: ExpectedEdge, nodes: Mapping[str, tuple[str, ...]], *, check_label: bool = True
) -> tuple[Edge, ...]:
    """Produced edges that satisfy ``expected``.

    ``nodes`` maps an expected node id to the produced keys standing for it.  An
    endpoint that names no expected node falls back to being matched as a
    literal component name, so an expected edge can mention a box that is not
    itself listed in ``required_nodes``.  An endpoint that *is* declared uses
    that declaration's resolution even when it is empty — otherwise a node the
    author constrained with ``label_regex`` could be re-admitted here by key
    alone, and an edge would be credited to a box that failed its own check.
    """

    def endpoint(name: str) -> tuple[str, ...]:
        if name in nodes:
            return nodes[name]
        return matching_node_keys(graph, ExpectedNode(id=name))

    sources, targets = endpoint(expected.source), endpoint(expected.target)
    if not sources or not targets:
        return ()
    found = []
    for edge in graph.edges:
        if not edge_connects(edge, sources, targets, directed=expected.directed):
            continue
        if check_label and expected.label_regex is not None and not expected.label_regex.search(edge.label):
            continue
        found.append(edge)
    return tuple(found)


def forbidden_violations(graph: Graph, expected: ExpectedEdge, nodes: Mapping[str, tuple[str, ...]]) -> tuple[Edge, ...]:
    """Produced edges that break a prohibition.

    A prohibition is read more broadly than a requirement: a ``<->`` between the
    pair violates a directed ``forbidden_edge`` whichever way round d2 stored
    it, because it does assert the flow we banned.
    """

    witnesses = list(edge_witnesses(graph, expected, nodes))
    if expected.directed:
        reversed_spec = ExpectedEdge(
            source=expected.target, target=expected.source, directed=True, label_regex=expected.label_regex
        )
        witnesses.extend(
            edge for edge in edge_witnesses(graph, reversed_spec, nodes) if edge.connector == "<->"
        )
    seen: set[Edge] = set()
    unique = []
    for edge in witnesses:
        if edge not in seen:
            seen.add(edge)
            unique.append(edge)
    return tuple(unique)


def describe_edge(edge: Edge) -> str:
    label = f": {edge.label}" if edge.label else ""
    return f"{edge.source} {edge.connector} {edge.target}{label}"


# --------------------------------------------------------------------------- expectation loading


def _regex(value: Any, where: str) -> re.Pattern[str] | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ExpectationError(f"{where} must be a string regular expression")
    try:
        return re.compile(value)
    except re.error as exc:
        raise ExpectationError(f"{where} is not a valid regular expression: {exc}") from exc


def _mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ExpectationError(f"{where} must be an object")
    return value


def _sequence(value: Any, where: str) -> Sequence[Any]:
    if value is None:
        return ()
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise ExpectationError(f"{where} must be a list")
    return value


def _node_spec(raw: Any, where: str) -> ExpectedNode:
    item = _mapping(raw, where)
    identifier = item.get("id")
    if not isinstance(identifier, str) or not identifier.strip():
        raise ExpectationError(f"{where}.id must be a non-empty string")
    aliases = tuple(str(a) for a in _sequence(item.get("aliases"), f"{where}.aliases"))
    return ExpectedNode(
        id=identifier, aliases=aliases, label_regex=_regex(item.get("label_regex"), f"{where}.label_regex")
    )


def _edge_spec(raw: Any, where: str) -> ExpectedEdge:
    item = _mapping(raw, where)
    source, target = item.get("from"), item.get("to")
    for name, value in (("from", source), ("to", target)):
        if not isinstance(value, str) or not value.strip():
            raise ExpectationError(f"{where}.{name} must be a non-empty string")
    directed = item.get("directed", True)
    if not isinstance(directed, bool):
        raise ExpectationError(f"{where}.directed must be true or false")
    required_label = item.get("required_label", False)
    if not isinstance(required_label, bool):
        raise ExpectationError(f"{where}.required_label must be true or false")
    return ExpectedEdge(
        source=str(source),
        target=str(target),
        directed=directed,
        label_regex=_regex(item.get("label_regex"), f"{where}.label_regex"),
        required_label=required_label,
    )


def load_expectation(path: Path) -> Expectation:
    """Read and validate an expectation file, or explain why it is unusable."""

    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise ExpectationError(f"cannot read the expectation file {path}: {exc}") from exc
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ExpectationError(f"the expectation file {path} is not valid JSON: {exc}") from exc
    root = _mapping(raw, "expectation")
    case_id = root.get("case_id")
    if not isinstance(case_id, str) or not case_id.strip():
        raise ExpectationError(f"the expectation file {path} needs a non-empty case_id")
    max_extra = root.get("max_extra_edges", 0)
    if isinstance(max_extra, bool) or not isinstance(max_extra, int) or max_extra < 0:
        raise ExpectationError("expectation.max_extra_edges must be a non-negative integer")
    allow_extra_nodes = root.get("allow_extra_nodes", True)
    if not isinstance(allow_extra_nodes, bool):
        raise ExpectationError("expectation.allow_extra_nodes must be true or false")
    return Expectation(
        case_id=case_id,
        description=str(root.get("description", "")),
        required_nodes=tuple(
            _node_spec(item, f"expectation.required_nodes[{i}]")
            for i, item in enumerate(_sequence(root.get("required_nodes"), "expectation.required_nodes"))
        ),
        required_edges=tuple(
            _edge_spec(item, f"expectation.required_edges[{i}]")
            for i, item in enumerate(_sequence(root.get("required_edges"), "expectation.required_edges"))
        ),
        forbidden_edges=tuple(
            _edge_spec(item, f"expectation.forbidden_edges[{i}]")
            for i, item in enumerate(_sequence(root.get("forbidden_edges"), "expectation.forbidden_edges"))
        ),
        allow_extra_nodes=allow_extra_nodes,
        max_extra_edges=max_extra,
    )


# --------------------------------------------------------------------------- checks


@dataclass
class Outcome:
    """A finished measurement: a score in 0..1 plus everything a human needs to debug it."""

    score: float
    detail: dict[str, Any] = field(default_factory=dict)


def _graph_summary(graph: Graph) -> dict[str, Any]:
    return {
        "node_count": len(graph.nodes),
        "edge_count": len(graph.edges),
        "nodes": [f"{n.key}: {n.label}" if n.label else n.key for n in graph.nodes],
        "edges": [describe_edge(e) for e in graph.edges],
    }


def _resolve_nodes(graph: Graph, expectation: Expectation) -> dict[str, tuple[str, ...]]:
    return {spec.id: matching_node_keys(graph, spec) for spec in expectation.required_nodes}


def check_renders(graph: Graph) -> Outcome:
    return Outcome(score=1.0, detail={"compiles": True, "graph": _graph_summary(graph)})


def check_semantics(graph: Graph, expectation: Expectation) -> Outcome:
    """Fraction of required nodes and edges the diagram actually contains."""

    nodes = _resolve_nodes(graph, expectation)
    satisfied: list[str] = []
    missed: list[str] = []
    for spec in expectation.required_nodes:
        (satisfied if nodes[spec.id] else missed).append(f"node {spec.describe()}")
    for spec in expectation.required_edges:
        witnesses = edge_witnesses(graph, spec, nodes)
        (satisfied if witnesses else missed).append(f"edge {spec.describe()}")
    total = len(satisfied) + len(missed)
    detail = {
        "satisfied": satisfied,
        "missed": missed,
        "satisfied_count": len(satisfied),
        "total_requirements": total,
        "node_resolution": {name: list(keys) for name, keys in nodes.items()},
        "graph": _graph_summary(graph),
    }
    if total == 0:
        detail["note"] = "the expectation declares no requirements, so nothing could fail"
        return Outcome(score=1.0, detail=detail)
    return Outcome(score=len(satisfied) / total, detail=detail)


def check_invented(graph: Graph, expectation: Expectation) -> Outcome:
    """Penalise flows nobody asked for — the diagram equivalent of a hallucination."""

    nodes = _resolve_nodes(graph, expectation)
    violations: list[str] = []
    for spec in expectation.forbidden_edges:
        for edge in forbidden_violations(graph, spec, nodes):
            violations.append(f"{describe_edge(edge)} (forbidden: {spec.describe()})")

    justified: set[Edge] = set()
    for spec in expectation.required_edges:
        justified.update(edge_witnesses(graph, spec, nodes, check_label=False))
    extra_edges = [edge for edge in graph.edges if edge not in justified]

    extra_nodes: list[str] = []
    if expectation.required_nodes:
        claimed = {key for keys in nodes.values() for key in keys}
        extra_nodes = [node.key for node in graph.nodes if node.key not in claimed]

    over_budget = len(extra_edges) > expectation.max_extra_edges
    too_many_nodes = bool(extra_nodes) and not expectation.allow_extra_nodes
    detail = {
        "forbidden_present": violations,
        "extra_edges": [describe_edge(edge) for edge in extra_edges],
        "extra_edge_count": len(extra_edges),
        "max_extra_edges": expectation.max_extra_edges,
        # Reported always, enforced only when the expectation opts in; a diagram
        # is allowed to draw more boxes than we prescribed unless it says not.
        "extra_nodes": extra_nodes,
        "allow_extra_nodes": expectation.allow_extra_nodes,
        "graph": _graph_summary(graph),
    }
    if violations or over_budget or too_many_nodes:
        return Outcome(score=0.0, detail=detail)
    return Outcome(score=1.0, detail=detail)


def _labelled_specs(expectation: Expectation) -> tuple[ExpectedEdge, ...]:
    marked = tuple(spec for spec in expectation.required_edges if spec.required_label)
    if marked:
        return marked
    return tuple(spec for spec in expectation.required_edges if spec.label_regex is not None)


def check_labels(graph: Graph, expectation: Expectation) -> Outcome:
    """Fraction of the flows that must be named which actually carry a good name.

    Endpoint matching deliberately ignores ``label_regex`` here: an edge that
    exists but is labelled wrongly should cost a point on ``labels`` rather than
    vanish and be reported as a missing edge.
    """

    nodes = _resolve_nodes(graph, expectation)
    specs = _labelled_specs(expectation)
    passed: list[str] = []
    failed: list[dict[str, Any]] = []
    for spec in specs:
        witnesses = edge_witnesses(graph, spec, nodes, check_label=False)
        good = [
            edge
            for edge in witnesses
            if edge.label.strip() and (spec.label_regex is None or spec.label_regex.search(edge.label))
        ]
        if good:
            passed.append(f"{spec.describe()}: {good[0].label}")
        else:
            failed.append(
                {
                    "edge": spec.describe(),
                    "label_regex": spec.label_regex.pattern if spec.label_regex else None,
                    "found": [describe_edge(edge) for edge in witnesses] or "no such edge in the diagram",
                }
            )
    detail = {
        "labelled_edges_required": len(specs),
        "passed": passed,
        "failed": failed,
        "graph": _graph_summary(graph),
    }
    if not specs:
        detail["note"] = "no required_edge asks for a label, so there is nothing to score"
        return Outcome(score=1.0, detail=detail)
    return Outcome(score=len(passed) / len(specs), detail=detail)


def run_check(check: str, graph: Graph, expectation: Expectation | None) -> Outcome:
    if check == "renders":
        return check_renders(graph)
    if expectation is None:  # guarded by argument parsing; kept for callers using the API
        raise ExpectationError(f"the {check!r} check needs --expected")
    if check == "semantics":
        return check_semantics(graph, expectation)
    if check == "invented":
        return check_invented(graph, expectation)
    if check == "labels":
        return check_labels(graph, expectation)
    raise ExpectationError(f"unknown check: {check}")


# --------------------------------------------------------------------------- CLI


def _emit(check: str, outcome: Outcome, *, case_id: str | None = None) -> int:
    detail = dict(outcome.detail)
    if case_id:
        detail.setdefault("case_id", case_id)
    payload = {"score": round(float(outcome.score), 6), "check": check, "detail": detail}
    print(json.dumps(payload, sort_keys=False))
    return EXIT_OK


def _fail(message: str) -> int:
    """Report a measurement failure: the experiment is invalid, not the diagram."""

    print(f"check_diagram: {message}", file=sys.stderr)
    return EXIT_INFRASTRUCTURE


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="check_diagram.py",
        description="Score an agent-produced .d2 diagram against a declared expectation.",
        epilog=f"expectation file schema (v1):\n{EXPECTED_SCHEMA}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="directory the agent worked in (default: $STIKA_WORKSPACE, else the current directory)",
    )
    parser.add_argument("--diagram", default="diagram.d2", help="diagram path relative to the workspace")
    parser.add_argument("--expected", type=Path, default=None, help="path to the expectation JSON file")
    parser.add_argument("--check", required=True, choices=CHECKS, help="which property to score")
    parser.add_argument("--d2", default=os.environ.get("STIKA_D2", "d2"), help="d2 executable (default: d2)")
    parser.add_argument("--timeout", type=float, default=120, help="d2 render timeout in seconds")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    # Stika pipes the agent's text output in.  It is not needed to grade a file
    # on disk, but it must be drained so the harness never blocks on the write.
    try:
        if sys.stdin is not None and not sys.stdin.isatty():
            sys.stdin.read()
    except (OSError, ValueError):  # already closed, or not a real stream
        pass

    workspace = args.workspace or Path(os.environ.get("STIKA_WORKSPACE") or Path.cwd())
    expectation: Expectation | None = None
    if args.expected is not None:
        try:
            expectation = load_expectation(args.expected)
        except ExpectationError as exc:
            return _fail(str(exc))
    elif args.check != "renders":
        return _fail(f"the {args.check!r} check needs --expected")

    case_id = expectation.case_id if expectation else None
    diagram = Path(args.diagram)
    diagram = diagram if diagram.is_absolute() else workspace / diagram

    # From here on every failure is the agent's, and scores 0.0 with exit 0.
    if not diagram.is_file():
        return _emit(
            args.check,
            Outcome(0.0, {"compiles": False, "reason": "the agent produced no diagram", "diagram": str(diagram)}),
            case_id=case_id,
        )
    try:
        content = diagram.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return _emit(
            args.check,
            Outcome(0.0, {"compiles": False, "reason": f"the diagram could not be read: {exc}"}),
            case_id=case_id,
        )
    if not content.strip():
        return _emit(
            args.check,
            Outcome(0.0, {"compiles": False, "reason": "the diagram file is empty", "diagram": str(diagram)}),
            case_id=case_id,
        )

    try:
        graph = extract(diagram, d2=args.d2, timeout=args.timeout)
    except D2NotFound as exc:
        return _fail(str(exc))  # nothing was measured; do not blame the agent
    except D2Error as exc:
        return _emit(
            args.check,
            Outcome(0.0, {"compiles": False, "reason": str(exc), "diagram": str(diagram)}),
            case_id=case_id,
        )

    try:
        outcome = run_check(args.check, graph, expectation)
    except ExpectationError as exc:
        return _fail(str(exc))
    return _emit(args.check, outcome, case_id=case_id)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
