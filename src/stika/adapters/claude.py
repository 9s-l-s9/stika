"""Optional adapter for the installed Claude Code CLI.

Like the Codex adapter this is deliberately a subprocess bridge: authentication,
model availability, and network policy remain owned by the user's ``claude``
installation.  Nothing here imports an SDK or talks to an API, so a study is
always reproducible against *the agent the user actually runs* rather than
against a second, subtly different client this project would have to maintain.

The CLI is driven non-interactively as::

    claude -p --output-format stream-json --verbose [--model M]
           [--permission-mode P] [--add-dir W] [extra args]

with the prompt written to the process's stdin.  stdin is used instead of a
trailing argv entry because evaluation prompts routinely carry newlines, quotes
and multi-kilobyte task descriptions; ``claude -p`` reads stdin as the prompt
when no prompt argument is given (``--input-format text`` is the default).

Protocol version 2 adds ``workspace`` and ``artifacts`` to the request.  When a
workspace is present the adapter is already started inside it; the prompt names
it explicitly (agents that only see a working directory tend to write files
next to their inputs instead) and ``--add-dir`` re-grants access in case the
adapter was launched from elsewhere.  After the run, every declared artifact
that actually exists is announced as an ``artifact`` event.

Flags verified against ``claude --help`` for Claude Code 2.1.266:
``-p/--print``, ``--output-format {text,json,stream-json}``, ``--verbose``,
``--model``, ``--permission-mode {acceptEdits,auto,bypassPermissions,manual,
dontAsk,plan}``, ``--add-dir``, ``--allowedTools/--allowed-tools``.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence


#: ``--permission-mode`` values documented by ``claude --help`` (2.1.266).
PERMISSION_MODES = ("acceptEdits", "auto", "bypassPermissions", "manual", "dontAsk", "plan")
#: Most restrictive mode that still lets the agent write its artifacts: file
#: edits inside the working directory are accepted, anything else still has to
#: be asked for -- and in ``--print`` mode an unanswered prompt is a denial.
DEFAULT_PERMISSION_MODE = "acceptEdits"

#: Token counters summed out of ``usage`` objects when the CLI reports them.
USAGE_TOKEN_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)


def build_claude_command(
    model: str,
    *,
    executable: str = "claude",
    permission_mode: str = DEFAULT_PERMISSION_MODE,
    add_dirs: Sequence[str] = (),
    extra_args: Sequence[str] = (),
) -> list[str]:
    """Build the non-interactive Claude Code CLI invocation.

    ``--verbose`` is not cosmetic: ``--print`` combined with
    ``--output-format stream-json`` requires it in released CLI versions.  The
    prompt is *not* part of the command; it is written to the child's stdin by
    :func:`run_claude`.
    """

    command = [executable, "-p", "--output-format", "stream-json", "--verbose"]
    if model:
        command.extend(["--model", model])
    if permission_mode:
        command.extend(["--permission-mode", permission_mode])
    for directory in add_dirs:
        if directory:
            command.extend(["--add-dir", str(directory)])
    command.extend(str(arg) for arg in extra_args)
    return command


def _request() -> Mapping[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        raise ValueError("Claude adapter received no request")
    lines = [line for line in raw.splitlines() if line.strip()]
    if len(lines) != 1:
        raise ValueError("Claude adapter expects exactly one JSON request")
    value = json.loads(lines[0])
    if not isinstance(value, Mapping):
        raise ValueError("Claude adapter request must be a JSON object")
    return value


def request_workspace(request: Mapping[str, Any]) -> str:
    """Return the request's workspace path, or ``""`` for a v1 request."""

    value = request.get("workspace")
    return value if isinstance(value, str) and value.strip() else ""


def request_artifacts(request: Mapping[str, Any]) -> tuple[str, ...]:
    """Return the declared artifact names, tolerating absence and junk entries."""

    value = request.get("artifacts")
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return ()
    return tuple(item for item in value if isinstance(item, str) and item.strip())


def build_prompt(request: Mapping[str, Any], *, include_skill: bool = True) -> str:
    """Compose the prompt handed to the CLI.

    ``include_skill=False`` is the study's no-skill control condition: the
    candidate prompt must then contain no trace of the skill -- not its path,
    not its name, not the instruction to read ``SKILL.md`` -- while tool access
    and workspace instructions stay identical, so the only difference between
    the two arms is the skill itself.

    Honest limitation: this flag controls *the prompt only*.  It cannot
    guarantee the CLI does not autonomously discover a skill of its own, since
    ``claude`` also loads skills from the user's ``~/.claude/skills``, from a
    ``.claude/`` directory inside the working directory, and from installed
    plugins, plus any ``CLAUDE.md`` it finds.  For a genuinely faithful control
    arm, pass the CLI's own isolation flags through as well (for 2.1.266:
    ``--claude-arg --disable-slash-commands``, or ``--claude-arg --safe-mode``
    to also drop ``CLAUDE.md``, plugins and hooks) and use a workspace seeded
    only from the case fixtures.
    """

    prompt = request.get("prompt", "")
    if not isinstance(prompt, str):
        raise ValueError("Claude adapter request prompt must be a string")
    role = request.get("role", "candidate")
    if role == "judge":
        return "Act as an impartial evaluation judge. Return only the requested score.\n\n" + prompt

    sections: list[str] = []
    if include_skill:
        skill_root = request.get("skill_root", ".")
        sections.append(
            f"You are executing the Agent Skill located at {skill_root}. "
            "Read SKILL.md completely before acting, follow its instructions, and load only the "
            "references it requires. Do not modify the skill or repository."
        )
    else:
        sections.append(
            "Complete the task below directly, using the tools available to you. "
            "Do not modify the repository you were started from."
        )

    workspace = request_workspace(request)
    if workspace:
        instruction = (
            f"Your task workspace is {workspace}. It is already your working directory and it is "
            "the only place you may write: create every file you produce there."
        )
        artifacts = request_artifacts(request)
        if artifacts:
            instruction += " The expected output files are: " + ", ".join(artifacts) + "."
        sections.append(instruction)

    sections.append("User task:\n" + prompt)
    return "\n\n".join(sections)


def _iter_events(raw: str) -> Iterator[tuple[Mapping[str, Any] | None, str]]:
    """Yield ``(event, line)`` for each non-empty line; ``event`` is None for non-JSON."""

    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            yield None, line
            continue
        yield (value if isinstance(value, Mapping) else None), line


def _error_message(event: Mapping[str, Any]) -> str:
    for key in ("error", "message", "result", "subtype"):
        value = event.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, Mapping):
            nested = value.get("message")
            if isinstance(nested, str) and nested.strip():
                return nested.strip()
    return "unknown error"


def _is_failure(event: Mapping[str, Any]) -> bool:
    if event.get("type") == "error":
        return True
    if event.get("type") != "result":
        return False
    if event.get("is_error") is True:
        return True
    subtype = event.get("subtype")
    return isinstance(subtype, str) and subtype not in {"success", ""}


def _message_text(message: Any) -> str:
    """Extract the text of an assistant message across CLI content shapes."""

    if isinstance(message, str):
        return message.strip()
    if not isinstance(message, Mapping):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    parts: list[str] = []
    if isinstance(content, Sequence) and not isinstance(content, (str, bytes)):
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, Mapping) and block.get("type") in {"text", None}:
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
    return "\n".join(part for part in parts if part.strip()).strip()


def _extract_output(raw: str) -> str:
    """Pull the final assistant text out of a ``stream-json`` stream.

    Preference order: the terminal ``result`` event's ``result`` field, then the
    last assistant message, then -- if nothing at all parsed as JSON -- the raw
    text, so an older or differently configured CLI still produces a usable
    answer instead of an empty one.
    """

    final_result: str | None = None
    assistant_text = ""
    plain: list[str] = []
    saw_json = False
    for event, line in _iter_events(raw):
        if event is None:
            plain.append(line)
            continue
        saw_json = True
        if _is_failure(event):
            raise RuntimeError(f"Claude reported an error: {_error_message(event)}")
        kind = event.get("type")
        if kind == "result":
            value = event.get("result", event.get("output"))
            if isinstance(value, str):
                final_result = value
            continue
        if kind in {"assistant", "message"} or (kind is None and "message" in event):
            text = _message_text(event.get("message", event))
            if text:
                assistant_text = text
            continue
        if kind == "text":
            value = event.get("text")
            if isinstance(value, str) and value.strip():
                assistant_text = value.strip()
    if final_result is not None:
        return final_result.strip()
    if assistant_text:
        return assistant_text
    if not saw_json:
        return "\n".join(plain).strip()
    return ""


def _sum_usage(source: Mapping[str, Any], into: dict[str, float]) -> bool:
    found = False
    for key in USAGE_TOKEN_KEYS:
        value = source.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            into[key] = into.get(key, 0.0) + float(value)
            found = True
    return found


def _extract_usage(raw: str) -> dict[str, float]:
    """Sum token counters and carry the CLI's own cost figure through.

    The terminal ``result`` event reports usage for the whole session, so it is
    preferred; per-message usage is only summed when no result event carried
    any, which would otherwise double-count every turn.
    """

    usage: dict[str, float] = {}
    per_message: dict[str, float] = {}
    cost: float | None = None
    for event, _ in _iter_events(raw):
        if event is None:
            continue
        kind = event.get("type")
        if kind == "result":
            for key in ("total_cost_usd", "cost_usd", "cost"):
                value = event.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    cost = float(value)
                    break
            block = event.get("usage")
            if isinstance(block, Mapping):
                _sum_usage(block, usage)
            continue
        message = event.get("message")
        block = message.get("usage") if isinstance(message, Mapping) else event.get("usage")
        if isinstance(block, Mapping):
            _sum_usage(block, per_message)
    if not usage:
        usage = per_message
    if "input_tokens" in usage or "output_tokens" in usage:
        usage["tokens"] = usage.get("input_tokens", 0.0) + usage.get("output_tokens", 0.0)
    if cost is not None:
        usage["cost"] = cost
    return usage


def run_claude(
    request: Mapping[str, Any],
    *,
    model: str = "",
    executable: str = "claude",
    timeout: float | None = None,
    permission_mode: str = DEFAULT_PERMISSION_MODE,
    include_skill: bool = True,
    extra_args: Sequence[str] = (),
) -> tuple[str, str, dict[str, float]]:
    """Run one CLI turn and return ``(output, stderr, usage)``."""

    effective_prompt = build_prompt(request, include_skill=include_skill)
    workspace = request_workspace(request)
    cwd = workspace if workspace and Path(workspace).is_dir() else None
    command = build_claude_command(
        model,
        executable=executable,
        permission_mode=permission_mode,
        add_dirs=(workspace,) if workspace else (),
        extra_args=extra_args,
    )
    try:
        completed = subprocess.run(
            command,
            input=effective_prompt,
            text=True,
            capture_output=True,
            cwd=cwd,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"Claude executable not found: {executable}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Claude timed out after {exc.timeout}s") from exc
    if completed.returncode:
        detail = (completed.stderr or "").strip() or (completed.stdout or "").strip()
        raise RuntimeError(detail or f"Claude exited with status {completed.returncode}")
    return _extract_output(completed.stdout), completed.stderr, _extract_usage(completed.stdout)


def produced_artifacts(request: Mapping[str, Any]) -> list[str]:
    """Return the declared artifacts that exist in the workspace after the run."""

    workspace = request_workspace(request)
    if not workspace:
        return []
    root = Path(workspace)
    return [name for name in request_artifacts(request) if (root / name).exists()]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stika harness adapter for the Claude Code CLI")
    parser.add_argument("--model", default="")
    parser.add_argument("--executable", default="claude")
    parser.add_argument("--timeout", type=float, default=None)
    parser.add_argument(
        "--permission-mode",
        choices=PERMISSION_MODES,
        default=DEFAULT_PERMISSION_MODE,
        help="CLI permission mode (default: %(default)s, the least permissive mode that can write files)",
    )
    parser.add_argument(
        "--allowed-tools",
        "--allow-tool",
        action="append",
        default=[],
        metavar="TOOL",
        dest="allowed_tools",
        help="Restrict the CLI to these tools; repeatable (passed as --allowed-tools)",
    )
    parser.add_argument(
        "--claude-arg",
        action="append",
        default=[],
        metavar="ARG",
        dest="claude_args",
        help="Extra argument forwarded verbatim to the CLI; repeatable",
    )
    parser.add_argument(
        "--no-skill",
        action="store_true",
        help="Control condition: omit every mention of the skill from the prompt (see build_prompt)",
    )
    args = parser.parse_args(argv)
    extra_args: list[str] = []
    if args.allowed_tools:
        extra_args.extend(["--allowed-tools", ",".join(args.allowed_tools)])
    extra_args.extend(args.claude_args)
    try:
        request = _request()
        output, stderr, usage = run_claude(
            request,
            model=args.model,
            executable=args.executable,
            timeout=args.timeout,
            permission_mode=args.permission_mode,
            include_skill=not args.no_skill,
            extra_args=extra_args,
        )
        artifacts = produced_artifacts(request)
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"claude adapter error: {exc}", file=sys.stderr)
        return 2
    print(
        json.dumps(
            {
                "type": "trace",
                "name": "claude.request",
                "attributes": {
                    "model": args.model,
                    "permission_mode": args.permission_mode,
                    "skill_prompt": not args.no_skill,
                    "workspace": request_workspace(request),
                },
            },
            sort_keys=True,
        )
    )
    for name in artifacts:
        print(json.dumps({"type": "artifact", "path": name}, sort_keys=True))
    print(json.dumps({"type": "result", "output": output, "usage": usage}, sort_keys=True))
    if stderr:
        print(stderr, file=sys.stderr, end="" if stderr.endswith("\n") else "\n")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
