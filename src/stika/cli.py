from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from dataclasses import asdict
from pathlib import Path
from typing import Iterator, Sequence

from . import __version__
from .channels import ChannelStore, find_skill, install_skill, search_channel
from .config import init_config, load_config
from .errors import CommandError, StikaError, ValidationError
from .evaluation import has_comparable_delta, load_suite, run_experiment, scorecard_json, suite_uses_workspace
from .experiments import (
    EXPERIMENT_LOG,
    RESULTS,
    HypothesisRecord,
    append_experiment,
    current_hypothesis,
    experiment_log_path,
    format_experiments,
    hypothesis_path,
    read_experiments,
    row_from_scorecard,
    write_hypothesis,
)
from .git import create_hypothesis_branch, current_branch, current_revision, is_git_repository
from .guix import GuixSpec
from .harness import PROTOCOL_VERSION, HarnessExecution, execute_harness
from .models import HarnessProfile, HarnessRequest
from .promotion import check_promotion, promote, verify_scorecard_freshness
from .skill import inspect_skill, validate_skill
from .tracking import create_tracking_store, log_harness_execution
from .util import run_command, sha256_files, source_digest, stable_json, xdg_config_home
from .workspace import TaskWorkspace, WorkspaceProvider, list_evidence


# Paths inside a Guix container.  The task workspace is the only writable
# mount; the skill is exposed read-only beside it so an agent cannot edit the
# skill that is being measured.
CONTAINER_WORKSPACE = "/workspace"
CONTAINER_SKILL = "/skill"


def _channel_store() -> ChannelStore:
    return ChannelStore(xdg_config_home() / "stika" / "channels")


def _repo_root(path: Path) -> Path:
    result = run_command(["git", "-C", str(path), "rev-parse", "--show-toplevel"])
    return Path(result.stdout.strip()).resolve()


def _state_root(path: Path) -> Path:
    result = run_command(["git", "-C", str(path), "rev-parse", "--git-common-dir"])
    common = Path(result.stdout.strip())
    if not common.is_absolute():
        common = path / common
    root = common.resolve() / "stika"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _environment_digest(skill_root: Path) -> str:
    guix = skill_root / ".stika" / "guix"
    paths = [path for path in guix.rglob("*") if path.is_file()] if guix.is_dir() else []
    return sha256_files(paths, guix) if paths else "unmanaged"


def _revision_or_unversioned(path: Path) -> str:
    if not is_git_repository(path):
        return "unversioned"
    try:
        return current_revision(path)
    except CommandError:
        return "unborn"


def _guix_spec(skill_root: Path, profile: HarnessProfile, workspace: TaskWorkspace | None = None) -> GuixSpec | None:
    if not profile.guix:
        return None
    guix_dir = skill_root / ".stika" / "guix"
    channels = guix_dir / "channels.scm"
    manifest = guix_dir / "manifest.scm"
    if not channels.is_file() or not manifest.is_file():
        raise ValidationError("Guix execution requires .stika/guix/channels.scm and manifest.scm")
    if workspace is None:
        return GuixSpec(
            workspace=skill_root,
            command=profile.command,
            channels=channels,
            manifest=manifest,
            network=profile.network,
            allowed_env=profile.allowed_env,
            container_workspace=str(skill_root.resolve()),
        )
    return GuixSpec(
        workspace=workspace.root,
        command=profile.command,
        channels=channels,
        manifest=manifest,
        network=profile.network,
        allowed_env=profile.allowed_env,
        container_workspace=CONTAINER_WORKSPACE,
        exposed=((str(skill_root.resolve()), CONTAINER_SKILL),),
    )


def _profile(skill_root: Path, name: str | None = None) -> tuple[str, HarnessProfile]:
    config = load_config(skill_root)
    selected = name or config.default_harness
    if selected not in config.harnesses:
        raise ValidationError(f"Unknown harness {selected!r}; choose one of: {', '.join(config.harnesses)}")
    return selected, config.harnesses[selected]


def _execute(
    skill_root: Path,
    prompt: str,
    *,
    harness_name: str | None = None,
    role: str = "candidate",
    tracking: bool = True,
    profile: HarnessProfile | None = None,
    workspace: TaskWorkspace | None = None,
    case_id: str | None = None,
    repetition: int | None = None,
    side: str | None = None,
) -> HarnessExecution:
    if profile is None:
        selected, profile = _profile(skill_root, harness_name)
    else:
        selected = harness_name or "experiment"
    guix = _guix_spec(skill_root, profile, workspace)
    containerized = guix is not None and workspace is not None
    metadata: dict[str, object] = {"source_revision": _revision_or_unversioned(skill_root)}
    identity = {
        "case_id": case_id if case_id is not None else (workspace.case_id if workspace else None),
        "repetition": repetition if repetition is not None else (workspace.repetition if workspace else None),
        "side": side if side is not None else (workspace.side if workspace else None),
    }
    metadata.update({key: value for key, value in identity.items() if value is not None})
    request = HarnessRequest(
        schema_version=1,
        run_id=uuid.uuid4().hex,
        role=role,  # type: ignore[arg-type]
        skill_root=CONTAINER_SKILL if containerized else str(skill_root.resolve()),
        prompt=prompt,
        model=profile.model,
        metadata=metadata,
        workspace=(CONTAINER_WORKSPACE if containerized else str(workspace.root.resolve())) if workspace else None,
        artifacts=tuple(workspace.declared) if workspace else (),
    )
    cwd = workspace.root if workspace is not None else skill_root
    execution = execute_harness(profile, request, cwd=cwd, guix=guix)
    if tracking and is_git_repository(skill_root):
        state = _state_root(skill_root)
        db_uri = f"sqlite:///{(state / 'mlflow.db').as_posix()}"
        backend = load_config(skill_root).tracking_backend
        tracker = create_tracking_store(local_root=state / "tracking", tracking_uri=db_uri, backend=backend)
        with tracker.start_run(experiment=inspect_skill(skill_root).metadata.name, run_name=role) as run:
            log_harness_execution(
                run,
                execution,
                params={
                    "revision": request.metadata["source_revision"],
                    "environment_digest": _environment_digest(skill_root),
                    "harness": selected,
                    "model": profile.model,
                    "role": role,
                    **{k: str(v) for k, v in identity.items() if v is not None},
                },
            )
    return execution


@contextmanager
def _at_revision(repo: Path, revision: str) -> Iterator[Path]:
    if revision in {"WORKTREE", "."}:
        yield repo
        return
    repository_root = _repo_root(repo)
    skill_relative = repo.resolve().relative_to(repository_root)
    parent = Path(tempfile.mkdtemp(prefix="stika-worktree-"))
    target = parent / "checkout"
    run_command(["git", "-C", str(repository_root), "worktree", "add", "--detach", str(target), revision])
    try:
        skill_checkout = target / skill_relative
        if not skill_checkout.is_dir():
            raise ValidationError(f"Skill path does not exist at revision {revision}: {skill_relative}")
        yield skill_checkout
    finally:
        run_command(["git", "-C", str(repository_root), "worktree", "remove", "--force", str(target)], check=False)
        shutil.rmtree(parent, ignore_errors=True)


def _suite_path(root: Path, suite: str) -> Path:
    supplied = Path(suite)
    if supplied.is_file():
        return supplied
    for suffix in (".yaml", ".yml", ".json"):
        candidate = root / ".stika" / "evals" / f"{suite}{suffix}"
        if candidate.is_file():
            return candidate
    raise ValidationError(f"Evaluation suite not found: {suite}")


def _resolve_commit(root: Path, ref: str) -> str:
    if ref in {"WORKTREE", "."}:
        return "worktree"
    result = run_command(["git", "-C", str(root), "rev-parse", "--verify", f"{ref}^{{commit}}"], check=False)
    if result.returncode:
        raise ValidationError(f"Unknown Git revision: {ref}")
    return result.stdout.strip()


def _scorecard_path(root: Path, suite_id: str, hypothesis: str, candidate_commit: str, experiment_id: str) -> Path:
    key = "worktree" if candidate_commit == "worktree" else candidate_commit[:7]
    return root / ".stika" / "scorecards" / suite_id / f"{hypothesis}-{key}-{experiment_id}.json"


def _evaluate(
    root: Path,
    suite_name: str,
    baseline: str,
    candidate: str,
    harness_name: str | None,
    *,
    allow_command_graders: bool = False,
) -> tuple[dict, Path]:
    suite = load_suite(_suite_path(root, suite_name))
    config = load_config(root)
    selected = harness_name or config.default_harness
    hypothesis = current_hypothesis(root)
    if selected not in config.harnesses:
        raise ValidationError(f"Unknown harness {selected!r}")
    profile = config.harnesses[selected]
    experiment_id = uuid.uuid4().hex
    uses_workspace = suite_uses_workspace(suite)
    evidence_root = (_state_root(root) / "runs" / experiment_id) if uses_workspace else None

    def workspaces(side: str) -> WorkspaceProvider | None:
        if not uses_workspace:
            return None
        # Fixtures come from the experiment root, not from either checkout, so
        # both sides receive byte-identical task inputs.
        return WorkspaceProvider(side=side, fixtures_root=root, evidence_root=evidence_root)

    def runner(at: Path, side: str):
        def run(case, repetition, workspace=None):
            return _execute(
                at,
                case.prompt,
                harness_name=selected,
                profile=profile,
                workspace=workspace,
                case_id=case.id,
                repetition=repetition,
                side=side,
            )

        return run

    def judge(request: dict):
        judge_name = config.judge_harness
        if not judge_name:
            raise ValidationError("Suite uses an LLM judge but judge_harness is not configured")
        return _execute(root, stable_json(request), harness_name=judge_name, role="judge").result

    baseline_commit = _resolve_commit(root, baseline)
    candidate_commit = _resolve_commit(root, candidate)
    provenance = {
        "experiment_id": experiment_id,
        "harness_profile": asdict(profile),
        "hypothesis": hypothesis.slug,
        "branch": hypothesis.branch,
        "statement": hypothesis.statement,
        "baseline_ref": baseline,
        "candidate_ref": candidate,
        "baseline_commit": baseline_commit,
        "candidate_commit": candidate_commit,
        "environment_digest": _environment_digest(root),
        "harness": selected,
        "model": config.harnesses[selected].model,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "protocol_version": PROTOCOL_VERSION,
        # Relative to the Git-local state directory; the absolute path is
        # printed but never committed.
        "evidence": f"runs/{experiment_id}" if uses_workspace else None,
    }
    with _at_revision(root, baseline) as baseline_root, _at_revision(root, candidate) as candidate_root:
        # Refuse a confounded comparison before invoking either side. Environment
        # changes will need an explicit treatment mode; they are not implicit here.
        for side, at in (("baseline", baseline_root), ("candidate", candidate_root)):
            side_config = load_config(at)
            if side_config.harnesses.get(selected) != profile:
                raise ValidationError(f"{side} harness configuration differs from the experiment; align profiles before evaluating")
            environment = _environment_digest(at) if profile.guix else "unmanaged"
            expected_environment = _environment_digest(root) if profile.guix else "unmanaged"
            if environment != expected_environment:
                raise ValidationError(f"{side} environment differs from the experiment; align environments before evaluating")
            provenance[f"{side}_environment_digest"] = environment
            provenance[f"{side}_source_digest"] = source_digest(at)
        provenance["environment_digest"] = expected_environment
        executable = "guix" if profile.guix else profile.command[0]
        if not shutil.which(executable):
            raise ValidationError(f"Harness executable not found: {executable}")
        judge_fn = judge if config.judge_harness else None
        card = run_experiment(
            suite,
            runner(baseline_root, "baseline"),
            runner(candidate_root, "candidate"),
            judge=judge_fn,
            allow_command_graders=allow_command_graders,
            provenance=provenance,
            baseline_workspaces=workspaces("baseline"),
            candidate_workspaces=workspaces("candidate"),
            root=root,
        )
    destination = _scorecard_path(root, suite.id, hypothesis.slug, candidate_commit, experiment_id)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("x", encoding="utf-8") as handle:
        handle.write(scorecard_json(card))
    if evidence_root is not None:
        print(f"Evidence: {evidence_root}")
    return card, destination


def _cmd_channel(args: argparse.Namespace) -> None:
    store = _channel_store()
    if args.channel_command == "add":
        channel = store.add(args.name, args.source)
        print(f"Added channel {args.name} ({len(channel.skills)} skills)")
    elif args.channel_command == "update":
        channel = store.update(args.name)
        print(f"Updated channel {args.name} ({len(channel.skills)} skills)")
    else:
        for channel in store.list():
            print(f"{channel.name}\t{len(channel.skills)} skills\t{channel.source}")


def _cmd_search(args: argparse.Namespace) -> None:
    for channel in _channel_store().list():
        for entry in search_channel(channel, args.query):
            print(f"{channel.name}:{entry.id}\t{entry.revision}\t{entry.description}")


def _cmd_install(args: argparse.Namespace) -> None:
    if ":" not in args.skill:
        raise ValidationError("Skill must be identified as CHANNEL:SKILL")
    channel_name, skill_id = args.skill.split(":", 1)
    entry = find_skill(_channel_store().get(channel_name), skill_id)
    installed = install_skill(entry, args.destination)
    validate_skill(installed)
    print(installed)


def _cmd_init(args: argparse.Namespace) -> None:
    root = Path(args.path).resolve()
    validate_skill(root)
    new_repo = not is_git_repository(root)
    if new_repo and not args.yes:
        answer = input(f"Initialize a Git repository in {root}? [y/N] ").strip().lower()
        if answer not in {"y", "yes"}:
            raise ValidationError("Git initialization declined")
    if new_repo:
        run_command(["git", "init", str(root)])
    target = init_config(root, force=args.force, codex_model=args.codex_model, tracking_backend=args.tracking)
    print(target)


def _skill_resources(root: Path) -> list[str]:
    """List the skill's own files, not Git internals or generated records."""

    resources: list[str] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        head = relative.parts[0]
        if head == ".git" or "__pycache__" in relative.parts:
            continue
        resources.append(str(relative))
    return resources


def _cmd_inspect(args: argparse.Namespace) -> None:
    doc = inspect_skill(args.path)
    validate_skill(doc.root)
    payload = {
        "root": str(doc.root.resolve()),
        "name": doc.metadata.name,
        "description": doc.metadata.description,
        "license": doc.metadata.license,
        "compatibility": doc.metadata.compatibility,
        "metadata": doc.metadata.metadata,
        "allowed_tools": doc.metadata.allowed_tools,
        "resources": sorted(_skill_resources(doc.root)),
        "stika_initialized": (doc.root / ".stika" / "config.toml").is_file(),
    }
    print(stable_json(payload, indent=2))


def _cmd_run(args: argparse.Namespace) -> None:
    root = Path(args.path).resolve()
    validate_skill(root)
    prompt = args.prompt if args.prompt is not None else sys.stdin.read()
    if not prompt:
        raise ValidationError("Provide --prompt or pipe a prompt on stdin")
    execution = _execute(root, prompt, harness_name=args.harness)
    print(execution.result.output)


def _cmd_hypothesis(args: argparse.Namespace) -> None:
    root = Path(args.path).resolve()
    doc = inspect_skill(root)
    if not args.expect.strip():
        raise ValidationError("--expect requires a one-line statement of the expected effect")
    base_branch = current_branch(root) or "HEAD"
    base_revision = _resolve_commit(root, args.base or "HEAD")
    branch = create_hypothesis_branch(root, skill=doc.metadata.name, hypothesis=args.hypothesis, base=args.base)
    record = HypothesisRecord(
        slug=args.hypothesis,
        statement=args.expect.strip(),
        branch=branch,
        base_branch=base_branch,
        base_revision=base_revision,
    )
    target = write_hypothesis(root, record)
    print(f"Created {branch}\nBaseline: {base_revision}\nHypothesis: {record.statement}\nRecord: {target}")


def _format_score(value: float | None, spec: str = "g") -> str:
    return format(value, spec) if value is not None else "unavailable"


def _print_primary(card: dict) -> None:
    primary = card.get("primary", {})
    metric = card.get("primary_metric", {})
    if metric and primary:
        baseline = primary.get("baseline")
        candidate = primary.get("candidate")
        delta = primary.get("delta") if has_comparable_delta(card) else None
        print(
            f"Primary metric {metric['name']} ({metric['direction']} is better): "
            f"baseline {_format_score(baseline)}, "
            f"candidate {_format_score(candidate)}, "
            f"delta {_format_score(delta, '+g')}"
        )
    candidate = card["metrics"]["candidate"]
    print(
        "Secondary (candidate): "
        + ", ".join(
            f"{k}={candidate[k]:g}"
            for k in ("cost", "tokens", "latency_seconds", "crash_rate", "invalid_rate")
            if k in candidate
        )
    )
    _print_validity(card)


def _print_validity(card: dict) -> None:
    """Warn loudly when part of the experiment could not be measured.

    An unmeasured case is missing data, not a low score, so it is excluded
    from the aggregate; saying so is what keeps the remaining numbers honest.
    """

    validity = card.get("validity")
    if not isinstance(validity, dict) or validity.get("complete", True):
        return
    for side in ("baseline", "candidate"):
        info = validity.get(side)
        if not isinstance(info, dict) or not info.get("invalid"):
            continue
        cases = ", ".join(info.get("invalid_cases", [])) or "unknown cases"
        print(
            f"WARNING: {info['invalid']} of {info['case_repetitions']} {side} case-repetitions could not be "
            f"measured ({cases}). They are excluded from the metrics; this comparison is incomplete.",
            file=sys.stderr,
        )


def _cmd_evaluate(args: argparse.Namespace) -> None:
    root = Path(args.path).resolve()
    baseline = args.baseline or current_hypothesis(root).base_revision
    card, destination = _evaluate(
        root, args.suite, baseline, args.candidate, args.harness, allow_command_graders=args.allow_command_graders
    )
    print(f"Scorecard: {destination}")
    _print_primary(card)


def _latest_scorecard(root: Path, suite_id: str, hypothesis: str) -> Path:
    directory = root / ".stika" / "scorecards" / suite_id
    candidates = sorted(directory.glob(f"{hypothesis}-*.json"), key=lambda p: p.stat().st_mtime) if directory.is_dir() else []
    if not candidates:
        raise ValidationError(f"No scorecard for hypothesis {hypothesis!r} and suite {suite_id!r}; run `stika evaluate` first")
    return candidates[-1]


def _changed_files(repo: Path, scope: str) -> list[str]:
    status = run_command(["git", "-C", str(repo), "status", "--porcelain=v1", "--untracked-files=all", "--", scope])
    files: list[str] = []
    for line in status.stdout.splitlines():
        if not line.strip():
            continue
        path = line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        files.append(path)
    return files


def _record_commit(repo: Path, paths: list[str], message: str, trailers: list[str]) -> str:
    run_command(["git", "-C", str(repo), "add", "--", *paths])
    run_command(["git", "-C", str(repo), "commit", "-m", message.rstrip() + "\n\n" + "\n".join(trailers)])
    return current_revision(repo)


def _cmd_conclude(args: argparse.Namespace) -> None:
    root = Path(args.path).resolve()
    if args.result not in RESULTS:
        raise ValidationError(f"Result must be one of: {', '.join(RESULTS)}")
    suite_file = _suite_path(root, args.suite)
    suite = load_suite(suite_file)
    hypothesis = current_hypothesis(root)
    scorecard_path = Path(args.scorecard).resolve() if args.scorecard else _latest_scorecard(root, suite.id, hypothesis.slug)
    scorecard = json.loads(scorecard_path.read_text(encoding="utf-8"))
    provenance = scorecard.get("provenance", {})
    if provenance.get("hypothesis") != hypothesis.slug:
        raise ValidationError(f"Scorecard belongs to hypothesis {provenance.get('hypothesis')!r}, not {hypothesis.slug!r}")
    verify_scorecard_freshness(
        scorecard,
        suite=suite,
        candidate_source_digest=source_digest(root),
        candidate_commit=current_revision(root),
    )
    repo = _repo_root(root)
    scope = os.path.relpath(root, repo)
    scorecard_rel = os.path.relpath(scorecard_path, repo)
    append_experiment(root, row_from_scorecard(scorecard, args.result, os.path.relpath(scorecard_path, root)))
    record_paths = [
        os.path.relpath(experiment_log_path(root), repo),
        scorecard_rel,
        os.path.relpath(hypothesis_path(root, hypothesis.slug), repo),
        os.path.relpath(suite_file, repo),  # the eval set is part of the evidence
    ]
    print(f"Scorecard: {scorecard_path}")
    _print_primary(scorecard)
    trailers = [
        f"Stika-Hypothesis: {hypothesis.slug}",
        f"Stika-Suite: {suite.id}",
        f"Stika-Scorecard: {scorecard.get('suite_digest')}",
        f"Stika-Result: {args.result}",
    ]
    if args.result != "kept":
        commit = _record_commit(repo, record_paths, f"{args.result.capitalize()} hypothesis {hypothesis.slug}\n\n{hypothesis.statement}", trailers)
        print(f"Recorded {args.result} in {EXPERIMENT_LOG} ({commit[:7]} on {hypothesis.branch}).")
        print(f"The skill changes stay on {hypothesis.branch}; switch back with `git switch {hypothesis.base_branch}`.")
        return
    baseline_commit = provenance.get("baseline_commit")
    if isinstance(baseline_commit, str) and baseline_commit != "worktree":
        diff = run_command(["git", "-C", str(repo), "diff", baseline_commit, "--", scope], check=False)
        if diff.returncode == 0 and diff.stdout:
            print("Candidate diff:\n" + diff.stdout)
        elif diff.returncode:
            print(f"Warning: unable to display candidate diff from {baseline_commit}", file=sys.stderr)
    report = check_promotion(scorecard, suite.gates)
    for gate in report.gates:
        print(f"{'PASS' if gate.passed else 'WARN'} {gate.name}: {gate.reason}")
    override = args.override
    override_reason = args.override_reason
    if not report.passed and not override:
        if args.yes:
            raise ValidationError("Failed gates require --override and --override-reason in non-interactive mode")
        confirmed = input("Gates failed. Keep and commit anyway? [y/N] ").strip().lower() in {"y", "yes"}
        override = confirmed
        override_reason = "interactive user confirmation" if confirmed else None
    elif args.yes:
        confirmed = True
    else:
        confirmed = input("Commit this candidate, scorecard, and log row? [y/N] ").strip().lower() in {"y", "yes"}
    paths = sorted(set(_changed_files(repo, scope)) | set(record_paths))
    print("Files to commit:\n  " + "\n  ".join(paths))
    result = promote(
        repo,
        scorecard,
        paths=paths,
        gates=suite.gates,
        override=override,
        override_reason=override_reason,
        confirm=confirmed,
        result="kept",
        message=args.message,
    )
    print(stable_json(result, indent=2))
    if result.get("committed"):
        print(f"Kept on {hypothesis.branch}. Stika never merges; integrate with e.g. `git switch {hypothesis.base_branch} && git merge --ff-only {hypothesis.branch}`.")


def _cmd_log(args: argparse.Namespace) -> None:
    root = Path(args.path).resolve()
    rows = read_experiments(root)
    if args.json:
        print(stable_json([row.as_dict() for row in rows], indent=2))
    elif rows:
        print(format_experiments(rows))
    else:
        print(f"No experiments recorded in {EXPERIMENT_LOG}")


def _cmd_evidence(args: argparse.Namespace) -> None:
    """Show the raw material behind a scorecard without needing MLflow."""

    root = Path(args.path).resolve()
    runs = _state_root(root) / "runs"
    if args.experiment:
        runs = runs / args.experiment
        if not runs.is_dir():
            raise ValidationError(f"No retained evidence for experiment {args.experiment}: {runs}")
    records = list_evidence(runs)
    if args.json:
        print(stable_json(records, indent=2))
        return
    if not records:
        print(f"No retained run evidence under {runs}")
        return
    for record in records:
        produced = ", ".join(record.get("produced_artifacts", [])) or "-"
        missing = ", ".join(record.get("missing_artifacts", [])) or "-"
        print(f"{record.get('side', '?')}\t{record.get('case_id', '?')}#{record.get('repetition', '?')}\t{record.get('status', '?')}")
        print(f"  artifacts: {produced}\tmissing: {missing}")
        print(f"  directory: {record['directory']}")


def _cmd_ui(args: argparse.Namespace) -> None:
    root = Path(args.path).resolve()
    if load_config(root).tracking_backend != "mlflow":
        raise ValidationError("stika ui requires [tracking] backend = \"mlflow\" in .stika/config.toml")
    state = _state_root(root)
    if not shutil.which("mlflow"):
        raise ValidationError("MLflow executable is not installed")
    uri = f"sqlite:///{(state / 'mlflow.db').as_posix()}"
    completed = subprocess.run(["mlflow", "ui", "--backend-store-uri", uri, "--host", args.host, "--port", str(args.port)], check=False)
    if completed.returncode:
        raise ValidationError(f"MLflow UI exited with status {completed.returncode}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="stika", description="Engineer and evaluate Agent Skills reproducibly")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    channel = commands.add_parser("channel", help="Manage skill channels")
    channel_commands = channel.add_subparsers(dest="channel_command", required=True)
    add = channel_commands.add_parser("add")
    add.add_argument("name"); add.add_argument("source")
    update = channel_commands.add_parser("update"); update.add_argument("name")
    channel_commands.add_parser("list")

    search = commands.add_parser("search"); search.add_argument("query")
    install = commands.add_parser("install"); install.add_argument("skill"); install.add_argument("destination")
    init = commands.add_parser("init"); init.add_argument("path", nargs="?", default="."); init.add_argument("--force", action="store_true"); init.add_argument("--yes", action="store_true"); init.add_argument("--codex-model"); init.add_argument("--tracking", choices=("local", "mlflow"), default="local")
    inspect = commands.add_parser("inspect"); inspect.add_argument("path", nargs="?", default=".")
    run = commands.add_parser("run"); run.add_argument("--path", default="."); run.add_argument("--prompt"); run.add_argument("--harness")
    hypothesis = commands.add_parser("hypothesis", help="Create a hypothesis branch with a stated expected effect"); hypothesis.add_argument("hypothesis"); hypothesis.add_argument("--expect", required=True, help="One line: 'we expect change X to improve metric Y'"); hypothesis.add_argument("--path", default="."); hypothesis.add_argument("--base")
    evaluate = commands.add_parser("evaluate", help="Run the experiment: baseline vs. candidate under identical conditions"); evaluate.add_argument("--suite", required=True); evaluate.add_argument("--path", default="."); evaluate.add_argument("--baseline", help="Defaults to the hypothesis base revision"); evaluate.add_argument("--candidate", default="WORKTREE"); evaluate.add_argument("--harness"); evaluate.add_argument("--allow-command-graders", action="store_true", help="Permit graders that run commands on the host")
    conclude = commands.add_parser("conclude", help="Record kept / discarded / inconclusive; promote on kept"); conclude.add_argument("result", choices=RESULTS); conclude.add_argument("--suite", required=True); conclude.add_argument("--path", default="."); conclude.add_argument("--scorecard"); conclude.add_argument("--override", action="store_true"); conclude.add_argument("--override-reason"); conclude.add_argument("--yes", action="store_true"); conclude.add_argument("--message")
    evidence = commands.add_parser("evidence", help="List retained task outputs and artifacts for an experiment"); evidence.add_argument("--path", default="."); evidence.add_argument("--experiment", help="Experiment id from a scorecard's provenance"); evidence.add_argument("--json", action="store_true")
    log = commands.add_parser("log", help="Show the experiment log"); log.add_argument("--path", default="."); log.add_argument("--json", action="store_true")
    ui = commands.add_parser("ui"); ui.add_argument("--path", default="."); ui.add_argument("--host", default="127.0.0.1"); ui.add_argument("--port", type=int, default=5000)
    return parser


def dispatch(args: argparse.Namespace) -> None:
    handlers = {
        "channel": _cmd_channel,
        "search": _cmd_search,
        "install": _cmd_install,
        "init": _cmd_init,
        "inspect": _cmd_inspect,
        "run": _cmd_run,
        "hypothesis": _cmd_hypothesis,
        "evaluate": _cmd_evaluate,
        "conclude": _cmd_conclude,
        "evidence": _cmd_evidence,
        "log": _cmd_log,
        "ui": _cmd_ui,
    }
    handlers[args.command](args)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        dispatch(args)
        return 0
    except (StikaError, json.JSONDecodeError) as exc:
        print(f"stika: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("stika: interrupted", file=sys.stderr)
        return 130
