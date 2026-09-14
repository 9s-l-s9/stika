"""Offline harness that exposes a skill document to deterministic graders."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence


def load_request() -> Mapping[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        raise ValueError("skill snapshot harness received no request")
    value = json.loads(raw)
    if not isinstance(value, Mapping):
        raise ValueError("skill snapshot request must be a JSON object")
    return value


def snapshot(request: Mapping[str, Any]) -> str:
    root_value = request.get("skill_root")
    if not isinstance(root_value, str) or not root_value:
        raise ValueError("skill snapshot request requires skill_root")
    root = Path(root_value).resolve()
    skill_file = root / "SKILL.md"
    if not skill_file.is_file():
        raise ValueError(f"SKILL.md not found under {root}")
    return skill_file.read_text(encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    del argv
    try:
        request = load_request()
        output = snapshot(request)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"skill snapshot harness error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"type": "trace", "name": "skill.snapshot"}, sort_keys=True))
    print(json.dumps({"type": "result", "output": output}, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
