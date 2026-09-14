"""Deterministic fixture harness for protocol tests and demonstrations."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Mapping, Sequence


def _request_from_stdin() -> Mapping[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        raise ValueError("fixture harness received no request")
    lines = [line for line in raw.splitlines() if line.strip()]
    if len(lines) != 1:
        raise ValueError("fixture harness expects exactly one JSON request")
    request = json.loads(lines[0])
    if not isinstance(request, Mapping):
        raise ValueError("fixture harness request must be a JSON object")
    return request


def fixture_output(request: Mapping[str, Any], *, prefix: str = "", suffix: str = "", uppercase: bool = False) -> str:
    prompt = request.get("prompt", "")
    if not isinstance(prompt, str):
        raise ValueError("fixture harness request prompt must be a string")
    output = prefix + prompt + suffix
    return output.upper() if uppercase else output


def emit(request: Mapping[str, Any], *, prefix: str = "", suffix: str = "", uppercase: bool = False) -> None:
    output = fixture_output(request, prefix=prefix, suffix=suffix, uppercase=uppercase)
    print(json.dumps({"type": "trace", "name": "fixture.request", "run_id": request.get("run_id", "")}, sort_keys=True))
    print(
        json.dumps(
            {
                "type": "result",
                "output": output,
                "metrics": {"characters": float(len(output)), "words": float(len(output.split()))},
                "usage": {"input_characters": float(len(str(request.get("prompt", ""))))},
            },
            sort_keys=True,
        )
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic Stika harness fixture")
    parser.add_argument("--prefix", default="")
    parser.add_argument("--suffix", default="")
    parser.add_argument("--uppercase", action="store_true")
    args = parser.parse_args(argv)
    try:
        request = _request_from_stdin()
        emit(request, prefix=args.prefix, suffix=args.suffix, uppercase=args.uppercase)
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"fixture harness error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
