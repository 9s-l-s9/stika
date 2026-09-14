# Text-based diagramming tools for this task

Read this only when the user asks why this skill uses D2, or asks for a different
tool or output format.

This is a comparison for **one specific job**: an agent generates a static,
directed dataflow diagram of an ML system from a written description, and a
grader later checks the rendered artifact against that description. It is not a
general ranking. Several of the tools below are better than D2 at other jobs.

## Criteria, in the order that decided it

1. **Machine-checkable output.** Can a grader recover the semantic graph *the
   tool actually compiled* — nodes, directed edges, labels — from the rendered
   artifact, rather than re-parsing the source text? Re-parsing the source only
   tells you what the agent wrote, not what the renderer understood; a typo that
   silently creates an extra node passes a source parser and fails a reader.
2. **Local, offline, deterministic rendering** from a single binary — no browser,
   no JVM, no network.
3. **Ergonomics for an LLM writing the source** — forgiving syntax, few ways to
   be subtly wrong, loud failure modes.
4. **Expressiveness for ML systems** — containers as boundaries, a shape
   vocabulary that distinguishes stores and streams from services, labelled
   directed edges.
5. **Layout quality** at 10-25 nodes, which is where these diagrams sit.

## The tools

### D2

Terrastruct's declarative diagram language, implemented in Go and shipped as a
single static binary (`d2`). Bundles two layout engines, dagre (default) and ELK;
a third, TALA, is a separately licensed product. Outputs SVG, PNG, PDF, PPTX, GIF
and ASCII. Has containers, a named shape vocabulary (`cylinder`, `queue`,
`package`, `person`, and more), labelled connections, styling, themes, icons, and
multi-board layers.

Strengths here: the syntax is close to what an LLM writes unprompted
(`a -> b: label`), containers need no special prefix, shapes are named after what
they mean rather than their geometry, and rendering is one process invocation
with no runtime dependencies.

Weaknesses: a young project relative to the others, a smaller ecosystem, and few
third-party renderers embed it — a `.d2` file in a repository is not rendered
inline by GitHub the way a Mermaid block is. Layout is good but not
state-of-the-art, and dagre output at the upper end of this size range sometimes
needs a `direction` change to read well.

### Mermaid

A JavaScript diagramming library with a large family of diagram types
(flowchart, sequence, class, state, ER, gantt, and others). Renders in the
browser; the offline path is `@mermaid-js/mermaid-cli` (`mmdc`), which drives
headless Chromium through Puppeteer. Flowchart layout is dagre-based, with an
ELK option in recent versions.

Strengths, and they are real: Mermaid is the *ubiquitous* option. GitHub, GitLab,
many static site generators and note-taking tools render it inline from a
fenced code block, so the diagram lives in the Markdown rather than beside it as
a build product. It is also the format LLMs have seen the most of.

Weaknesses here: offline deterministic rendering means Node plus a headless
browser, which is a much heavier and less reproducible dependency than one static
binary. Its shape vocabulary is punctuation-based and geometric rather than
semantic. Labels containing parentheses, quotes, or other punctuation are a
recurring parse failure with terse errors. Identifiers do appear in the rendered
SVG, but their form varies across versions and diagram types, so a grader built
on them is coupled to a moving target.

### Graphviz / DOT

The mature option: a C implementation of a graph language and a family of layout
algorithms (`dot`, `neato`, `fdp`, `sfdp`, `circo`, `twopi`), in continuous use
since the early 1990s and backed by more layout research than anything else here.
Stable, fast, packaged everywhere.

Its machine-checkable story is genuinely excellent, and arguably better than
D2's: `dot -Tjson` emits the laid-out graph — node names, edges, geometry — as a
documented output format, and its SVG puts each node's name and each edge's
`a->b` form in a `<title>` element. That is a supported interface, not an
implementation detail.

Weaknesses here are on the authoring side. DOT is attribute soup: quoting rules
bite, `label=` is easy to forget, subgraphs only act as boundaries when named
`cluster_*`, and drawing an edge to a cluster needs `compound=true` with
`lhead`/`ltail`. Its shapes are geometric (`cylinder`, `component`, `folder` all
exist, but as drawing primitives). For an LLM writing source in one pass, that is
several more ways to be subtly wrong, and the default aesthetic is utilitarian.

### PlantUML

A Java tool with the broadest diagram-type coverage of anything here — sequence,
class, activity, component, deployment, state, use case, and, through the
C4-PlantUML standard library, C4 diagrams. Distributed as a JAR; some diagram
types lay out through Graphviz, with a pure-Java layout engine (Smetana) as an
alternative.

Strengths: unmatched breadth, a large body of examples, and excellent sequence
diagrams in particular. If the user wants a sequence diagram, PlantUML or Mermaid
is the right answer and this skill is the wrong one.

Weaknesses here: a JVM dependency, syntax that varies substantially between
diagram types (so an LLM's grasp of one does not transfer), fiddly layout control
that leans on tricks like hidden edges and `together` blocks, and SVG output that
was not designed to have a semantic graph recovered from it.

### Structurizr and the C4 model

C4 (Simon Brown) is a model of four abstraction levels — context, container,
component, code. Structurizr is its tooling: a DSL describing *one model* of
people, software systems, containers and relationships, from which multiple
consistent views are generated. The Structurizr CLI is a Java tool that exports
to PlantUML, Mermaid, DOT and others; rendering is delegated to those.

Strengths, and it wins a criterion outright: the model is the artifact. Grading
would read the model or its JSON workspace directly, which is a cleaner interface
than any rendered format. Describing a system once and generating several
consistent views is real discipline that ad-hoc diagramming does not give you.

Weaknesses here: the JVM, plus meaningful ceremony for a single picture. The C4
vocabulary also does not map cleanly onto an ML dataflow — a feature store, a
Kafka topic and a training job are all "containers" in C4 terms, which erases
exactly the distinction this skill's shape vocabulary exists to make. And because
rendering is delegated, you inherit the weaknesses of PlantUML or Mermaid anyway.

### diagrams (mingrammer, Python)

The non-declarative alternative: a Python library where you *write a program* that
constructs the graph, rendered through Graphviz, with a large icon set for AWS,
GCP, Azure, Kubernetes and on-premise components. It produces the best-looking
cloud architecture pictures of anything on this list.

It is the wrong shape for this task. The diagram does not exist until arbitrary
Python has been executed, so "the source" is a program rather than a checkable
artifact, and grading means running it. It also requires Python plus a Graphviz
installation.

## Comparison

| | D2 | Mermaid | Graphviz | PlantUML | Structurizr | diagrams |
|---|---|---|---|---|---|---|
| Machine-checkable rendered output | Yes, via SVG class keys (undocumented) | Partly; version-dependent ids | Yes, `-Tjson` and SVG `<title>` (documented) | Weak | Model/JSON is the artifact | Only after executing code |
| Single offline binary | Yes | No (Node + headless browser) | Yes | No (JVM) | No (JVM) | No (Python + Graphviz) |
| LLM authoring ergonomics | High | High | Medium | Medium | Medium | Medium (it is code) |
| Semantic shape vocabulary | Named shapes | Geometric | Geometric | Type-specific | C4 types only | Icon library |
| Containers as boundaries | First class | `subgraph`, limited | `cluster_*` plus `compound` | Yes | Central to the model | Clusters |
| Layout at 10-25 nodes | Good | Adequate | Excellent | Variable | Delegated | Delegated |
| Renders inline on GitHub | No | Yes | No | No | No | N/A (image) |

## The evidence for criterion 1

Verified locally against `d2 v0.7.1-HEAD`. D2 encodes each object's and each
connection's **resolved key** as base64 in the SVG `class` attribute of its `<g>`
element, with the edge's label as a `<text>` inside the same group:

```text
class="dHJhaW5pbmcuZmVhdHVyZV9zdG9yZQ=="  ->  training.feature_store
class="KHJlZ2lzdHJ5IC0mZ3Q7IHNlcnZpbmcuYXBpKVswXQ=="  ->  (registry -&gt; serving.api)[0]
```

Three properties follow, all checked:

- Keys are fully qualified, so container membership is recoverable
  (`training.feature_store`, not `feature_store`).
- The connection key records source, target and operator, so a **reversed arrow
  is detectable** and `--` is distinguishable from `->`.
- An unlabelled connection's group contains no `<text>` element, so a **missing
  edge label is detectable**.

This matters because the renderer becomes the parser: the grader compares against
d2's own resolved understanding of the diagram, not against a second, independent
reading of the source that could disagree with it. D2 v0.7.1 has no CLI export of
the compiled graph (`--stdout-format` accepts only image and text formats), so
the SVG is the only such interface.

**Maintenance risk, stated plainly:** these base64 `class` attributes are an
implementation detail of D2's SVG renderer, not a documented, stable API. They
could change between versions. Anything built on them should pin the D2 version
and fail loudly — a grader that finds no decodable class keys must report a
tooling error, never score the diagram zero.

## Decision

**Use D2.**

Criterion 1 eliminates PlantUML and `diagrams`, and leaves D2, Graphviz and
Structurizr. Criterion 2 eliminates Structurizr, which also loses on criterion 4
because C4's vocabulary flattens the store/stream/service distinction this task
depends on. Between D2 and Graphviz — where Graphviz has the better checkable
interface — criteria 3 and 4 decide it: D2's syntax gives an LLM fewer ways to be
subtly wrong in a single pass, and its named shapes and plain containers express
ML system structure directly, where DOT needs `cluster_*` conventions and
`compound=true` to say the same thing.

Mermaid's ubiquity is the strongest argument against this decision and the reason
to revisit it if the diagrams' destination changes from a checked artifact to a
Markdown file someone reads on GitHub.

## When to switch

| Situation | Use instead |
|---|---|
| The diagram must render inline in GitHub or GitLab Markdown | Mermaid |
| A sequence, state, class, or other behavioural diagram is wanted | Mermaid or PlantUML |
| The grader needs a documented, stable structured export, or the graph exceeds a few dozen nodes and layout dominates | Graphviz, with `-Tjson` |
| Several consistent views of one maintained architecture model are wanted | Structurizr and C4 |
| The output is a presentation-grade cloud architecture picture with vendor icons | diagrams (mingrammer) |
| Only a JVM or Node toolchain is available and no binary may be installed | PlantUML or Mermaid respectively |
