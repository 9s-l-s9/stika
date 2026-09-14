"""Optional adapter for the installed Codex CLI.

This adapter is deliberately a subprocess bridge: authentication, model
availability, and network policy remain owned by the user's Codex installation.
It does not import an SDK or make API calls itself.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from typing import Any, Mapping, Sequence


def build_codex_command(
    model: str,
    *,
    executable: str = "codex",
    extra_args: Sequence[str] = (),
) -> list[str]:
    """Build the non-interactive Codex CLI invocation.

    ``exec`` receives the prompt as its final argument.  ``--json`` asks the
    CLI for machine-readable events when supported; the adapter also accepts a
    plain-text response for compatibility with older installations.
    """

    command = [executable, "exec", "--json", "--skip-git-repo-check"]
    if model:
        command.extend(["--model", model])
    command.extend(extra_args)
    return command


def _request() -> Mapping[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        raise ValueError("Codex adapter received no request")
    lines = [line for line in raw.splitlines() if line.strip()]
    if len(lines) != 1:
        raise ValueError("Codex adapter expects exactly one JSON request")
    value = json.loads(lines[0])
    if not isinstance(value, Mapping):
        raise ValueError("Codex adapter request must be a JSON object")
    return value


def _extract_usage(raw: str) -> dict[str, float]:
    """Sum token usage from ``turn.completed`` events into the Stika usage contract."""

    usage: dict[str, float] = {}
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, Mapping) or event.get("type") != "turn.completed":
            continue
        turn = event.get("usage")
        if not isinstance(turn, Mapping):
            continue
        for key in ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_output_tokens"):
            value = turn.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                usage[key] = usage.get(key, 0.0) + float(value)
    if "input_tokens" in usage or "output_tokens" in usage:
        usage["tokens"] = usage.get("input_tokens", 0.0) + usage.get("output_tokens", 0.0)
    return usage


def _extract_output(raw: str) -> str:
    """Extract common Codex JSON event output, falling back to plain text."""

    text_lines: list[str] = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            text_lines.append(line)
            continue
        if isinstance(event, Mapping):
            if event.get("type") in {"thread.started", "turn.started", "turn.completed", "turn.failed", "error"}:
                if event.get("type") in {"turn.failed", "error"}:
                    raise RuntimeError(f"Codex reported an error: {event.get('message') or event.get('error')}")
                continue
            item = event.get("item")
            if isinstance(item, Mapping) and item.get("type") in {"agent_message", "message"}:
                value = item.get("text", item.get("content"))
                if isinstance(value, str):
                    text_lines.append(value)
                    continue
            # Different CLI versions use message/content/text/result fields.
            for key in ("output", "text", "content", "message", "result"):
                value = event.get(key)
                if isinstance(value, str):
                    text_lines.append(value)
                    break
    return "\n".join(text_lines).strip()


def run_codex(
    request: Mapping[str, Any],
    *,
    model: str = "",
    executable: str = "codex",
    timeout: float | None = None,
    extra_args: Sequence[str] = (),
) -> tuple[str, str, dict[str, float]]:
    prompt = request.get("prompt", "")
    if not isinstance(prompt, str):
        raise ValueError("Codex adapter request prompt must be a string")
    role = request.get("role", "candidate")
    skill_root = request.get("skill_root", ".")
    if role == "judge":
        effective_prompt = "Act as an impartial evaluation judge. Return only the requested score.\n\n" + prompt
    else:
        effective_prompt = (
            f"You are executing the Agent Skill located at {skill_root}. "
            "Read SKILL.md completely before acting, follow its instructions, and load only the references it requires. "
            "Do not modify the skill or repository.\n\nUser task:\n" + prompt
        )
    command = build_codex_command(model, executable=executable, extra_args=extra_args)
    try:
        completed = subprocess.run(
            [*command, effective_prompt],
            text=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"Codex executable not found: {executable}") from exc
    if completed.returncode:
        raise RuntimeError(completed.stderr.strip() or f"Codex exited with status {completed.returncode}")
    return _extract_output(completed.stdout), completed.stderr, _extract_usage(completed.stdout)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stika harness adapter for Codex CLI")
    parser.add_argument("--model", default="")
    parser.add_argument("--executable", default="codex")
    parser.add_argument("--timeout", type=float, default=None)
    parser.add_argument("--sandbox", choices=("read-only", "workspace-write"), default="read-only")
    parser.add_argument("--persistent", action="store_true")
    args = parser.parse_args(argv)
    try:
        request = _request()
        codex_args = ["--sandbox", args.sandbox]
        if not args.persistent:
            codex_args.append("--ephemeral")
        output, stderr, usage = run_codex(
            request,
            model=args.model,
            executable=args.executable,
            timeout=args.timeout,
            extra_args=codex_args,
        )
    except (ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"codex adapter error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"type": "trace", "name": "codex.request", "model": args.model}, sort_keys=True))
    print(json.dumps({"type": "result", "output": output, "usage": usage}, sort_keys=True))
    if stderr:
        print(stderr, file=sys.stderr, end="" if stderr.endswith("\n") else "\n")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
