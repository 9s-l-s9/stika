"""Extract the semantic graph of a ``.d2`` diagram by making d2 parse it.

Grading an ML system diagram means asking whether the agent drew the right
components joined by the right *directed* flows.  Answering that needs a parsed
graph, and the obvious route — writing a D2 parser — is the wrong one: D2 has
containers, scoped edges, ``_`` parent references, imports, globs and
substitutions, so a hand-rolled parser would disagree with d2 exactly where a
diagram is interesting, and every disagreement would be scored as the agent's
mistake.

So d2 is the parser.  When d2 renders to SVG it stamps each shape and each
connection with its own resolved key, base64-encoded, in the ``class``
attribute::

    <g class="b3V0ZXIuYQ==">          ->  'outer.a'
    <g class="b3V0ZXIuKGlubmVyLmIg…">  ->  'outer.(inner.b -> a)[0]'

Those keys come out of d2's compiler *after* it has resolved containers and
parent references, which is precisely the graph we want to grade.  A successful
render doubles as the compile check, and a failed render is d2's own error
message rather than ours.

Two properties of that encoding were verified against d2 v0.7.1 and are relied
on here:

* an edge key may be *scoped* by a container prefix, and both endpoints are
  then relative to that scope — ``outer.(inner.b -> a)[0]`` means
  ``outer.inner.b -> outer.a``.  d2 rewrites ``_`` parent references into this
  form, so prepending the prefix to both endpoints is always correct;
* keyed groups are emitted flat, as siblings, so a container's group does not
  contain its children's label text.  Label extraction still stops at any
  nested keyed element, to stay correct if that ever changes.
"""

from __future__ import annotations

import base64
import binascii
import html
import json
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

SVG_NS = "http://www.w3.org/2000/svg"
_TEXT = f"{{{SVG_NS}}}text"
_TSPAN = f"{{{SVG_NS}}}tspan"
_FOREIGN_OBJECT = f"{{{SVG_NS}}}foreignObject"

# A key such as ``outer.(inner.b -> a)[0]``: an optional container prefix, the
# two endpoints around a connector, and the index that separates parallel
# edges.  Anything that does not match this shape is a node key.
EDGE_KEY = re.compile(
    r"^(?P<prefix>(?:[^()]*\.)?)"
    r"\((?P<src>.+?)\s*(?P<conn>->|<->|<-|--)\s*(?P<dst>.+?)\)"
    r"\[(?P<index>\d+)\]$"
)

CONNECTORS = ("->", "<->", "<-", "--")


@dataclass(frozen=True)
class Node:
    """One shape in the diagram."""

    key: str
    """Full d2 key with container path, e.g. ``ingest.api``."""

    label: str
    """Rendered label text, e.g. ``Public API``.  Empty if d2 drew none."""


@dataclass(frozen=True)
class Edge:
    """One connection, with its endpoints resolved to full d2 keys."""

    source: str
    target: str
    connector: str
    """One of ``->``, ``<->``, ``--``.  ``<-`` is normalised away (see below)."""

    label: str


@dataclass(frozen=True)
class Graph:
    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]

    def node_keys(self) -> tuple[str, ...]:
        return tuple(node.key for node in self.nodes)

    def as_dict(self) -> dict[str, object]:
        return {
            "nodes": [{"key": n.key, "label": n.label} for n in self.nodes],
            "edges": [
                {"source": e.source, "target": e.target, "connector": e.connector, "label": e.label}
                for e in self.edges
            ],
        }


class D2Error(Exception):
    """The diagram could not be turned into a graph.

    Raised both when the diagram does not compile — a task failure, the agent's
    fault — and when d2 itself cannot be run — a measurement failure, nobody's
    fault but the harness's.  Callers that must tell those apart should catch
    :class:`D2NotFound` first.
    """


class D2NotFound(D2Error):
    """The ``d2`` executable is missing or not runnable: infrastructure, not a diagram defect."""


# --------------------------------------------------------------------------- SVG decoding


def _decode_key(token: str) -> str | None:
    """Return the d2 key a ``class`` token encodes, or ``None`` if it is not one.

    d2 mixes its base64 keys with plain styling classes (``shape``,
    ``connection``, ``fill-N7``, ``text-bold``, ``d2-svg``, ``d2-3858470986``).
    Most are rejected by strict base64 validation, but ``text`` is a valid
    four-character base64 word — it survives ``b64decode`` and is only rejected
    when its bytes fail to decode as UTF-8.  Control characters are refused too:
    a real d2 key never contains them, and it is the cheapest guard against some
    future styling class that happens to be well-formed base64.
    """

    try:
        raw = base64.b64decode(token, validate=True)
    except (binascii.Error, ValueError):
        return None
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    key = html.unescape(decoded).strip()
    if not key or any(char < " " or char == "\x7f" for char in key):
        return None
    return key


def _keyed_elements(root: ET.Element) -> list[tuple[str, ET.Element]]:
    """Every element carrying a decodable d2 key, in document order."""

    found: list[tuple[str, ET.Element]] = []
    for element in root.iter():
        for token in (element.get("class") or "").split():
            key = _decode_key(token)
            if key is not None:
                found.append((key, element))
                break  # at most one key class per element
    return found


def _text_segments(element: ET.Element, boundaries: set[int]) -> list[str]:
    """Collect label fragments belonging to ``element`` itself.

    Recursion stops at any descendant that carries its own d2 key, so a
    container never borrows a child's label.  Wrapped and multi-line labels are
    split into one ``<tspan>`` per visual line, which is why fragments are
    gathered individually and joined with a space rather than concatenated.
    """

    segments: list[str] = []
    for child in element:
        if id(child) in boundaries:
            continue
        if child.tag == _TEXT:
            spans = child.findall(_TSPAN)
            if spans:
                segments.extend("".join(span.itertext()) for span in spans)
            else:
                segments.append("".join(child.itertext()))
        else:
            segments.extend(_text_segments(child, boundaries))
    return segments


def _foreign_segments(element: ET.Element, boundaries: set[int]) -> list[str]:
    """Fallback for markdown/LaTeX labels, which d2 renders into a foreignObject."""

    segments: list[str] = []
    for child in element:
        if id(child) in boundaries:
            continue
        if child.tag == _FOREIGN_OBJECT:
            segments.append("".join(child.itertext()))
        else:
            segments.extend(_foreign_segments(child, boundaries))
    return segments


def _label_of(element: ET.Element, boundaries: set[int]) -> str:
    segments = _text_segments(element, boundaries) or _foreign_segments(element, boundaries)
    return re.sub(r"\s+", " ", " ".join(segments)).strip()


def _resolve_edge(key: str, label: str) -> Edge | None:
    """Turn an edge key into an :class:`Edge` with absolute endpoints.

    ``<-`` is rewritten as a ``->`` with the endpoints swapped so that callers
    comparing direction only ever see one arrow shape; ``<->`` and ``--`` carry
    their own meaning and are kept.
    """

    match = EDGE_KEY.match(key)
    if match is None:
        return None
    prefix = match.group("prefix")
    source = prefix + match.group("src").strip()
    target = prefix + match.group("dst").strip()
    connector = match.group("conn")
    if connector == "<-":
        source, target, connector = target, source, "->"
    return Edge(source=source, target=target, connector=connector, label=label)


def parse_svg(svg: str) -> Graph:
    """Build the graph from a d2-rendered SVG document."""

    try:
        root = ET.fromstring(svg)
    except ET.ParseError as exc:
        raise D2Error(f"d2 produced an SVG that could not be parsed: {exc}") from exc

    keyed = _keyed_elements(root)
    boundaries = {id(element) for _, element in keyed}

    nodes: set[Node] = set()
    edges: set[Edge] = set()
    for key, element in keyed:
        label = _label_of(element, boundaries - {id(element)})
        edge = _resolve_edge(key, label)
        if edge is not None:
            edges.add(edge)
        else:
            nodes.add(Node(key=key, label=label))

    return Graph(
        nodes=tuple(sorted(nodes, key=lambda n: (n.key, n.label))),
        edges=tuple(sorted(edges, key=lambda e: (e.source, e.target, e.connector, e.label))),
    )


# --------------------------------------------------------------------------- rendering


def _executable(d2: str) -> str:
    resolved = shutil.which(d2)
    if resolved:
        return resolved
    candidate = Path(d2)
    if candidate.is_file():
        return str(candidate)
    raise D2NotFound(f"the d2 executable is not installed or not on PATH: {d2}")


def render_svg(source: Path, *, d2: str = "d2", timeout: float = 120) -> str:
    """Render ``source`` to SVG in a temporary directory and return the document.

    The output never lands beside the source: the grader must not leave artefacts
    in the agent's workspace, where a later check could mistake them for the
    agent's own work.
    """

    source = Path(source)
    if not source.is_file():
        raise D2Error(f"no such d2 source file: {source}")
    executable = _executable(d2)
    with tempfile.TemporaryDirectory(prefix="d2graph-") as tmp:
        target = Path(tmp) / "render.svg"
        try:
            completed = subprocess.run(
                [executable, "--omit-version", str(source), str(target)],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:  # raced with us, or a broken symlink
            raise D2NotFound(f"the d2 executable could not be run: {executable}") from exc
        except subprocess.TimeoutExpired as exc:
            raise D2Error(f"d2 did not finish within {timeout:g}s while rendering {source.name}") from exc
        except OSError as exc:
            raise D2Error(f"d2 could not be run: {exc}") from exc
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip() or "no error output"
            raise D2Error(f"the diagram does not compile: {detail}")
        try:
            return target.read_text(encoding="utf-8")
        except OSError as exc:
            raise D2Error(f"d2 reported success but wrote no readable SVG: {exc}") from exc


def extract(source: Path, *, d2: str = "d2", timeout: float = 120) -> Graph:
    """Compile ``source`` with d2 and return its resolved semantic graph."""

    return parse_svg(render_svg(source, d2=d2, timeout=timeout))


# --------------------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Print the semantic graph of a .d2 diagram as JSON.")
    parser.add_argument("source", type=Path, help="path to the .d2 file")
    parser.add_argument("--d2", default="d2", help="d2 executable to use (default: d2)")
    parser.add_argument("--timeout", type=float, default=120, help="render timeout in seconds")
    args = parser.parse_args(argv)

    try:
        graph = extract(args.source, d2=args.d2, timeout=args.timeout)
    except D2Error as exc:
        print(str(exc), file=sys.stderr)
        return 3
    print(json.dumps(graph.as_dict(), indent=2, sort_keys=False))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
