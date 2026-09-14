import sys
from pathlib import Path

import pytest

from stika.errors import HarnessError
from stika.harness import execute_harness, parse_events
from stika.models import HarnessProfile, HarnessRequest


def test_parse_protocol_events():
    result = parse_events(
        [
            '{"type":"trace","name":"step"}',
            '{"type":"artifact","path":"answer.txt"}',
            '{"type":"result","output":"done","metrics":{"quality":0.75}}',
        ]
    )
    assert result.output == "done"
    assert result.metrics == {"quality": 0.75}
    assert result.artifacts == [{"path": "answer.txt"}]


def test_fixture_harness_executes_json_protocol():
    fixture = Path(__file__).parents[1] / "src/stika/adapters/fixture.py"
    profile = HarnessProfile((sys.executable, str(fixture)), timeout=5, guix=False, network=False)
    request = HarnessRequest(1, "run-1", "candidate", "/workspace", "hello", "fixture")
    execution = execute_harness(profile, request)
    assert execution.result.output == "hello"
    assert execution.result.metrics["characters"] == 5


def test_parse_protocol_requires_result():
    with pytest.raises(HarnessError, match="exactly one result"):
        parse_events(['{"type":"trace"}'])


def test_harness_timeout_is_reported():
    profile = HarnessProfile((sys.executable, "-c", "import time; time.sleep(1)"), timeout=0.01, guix=False)
    request = HarnessRequest(1, "run-timeout", "candidate", "/workspace", "hello", "fixture")
    with pytest.raises(HarnessError, match="timed out"):
        execute_harness(profile, request)


def test_crashing_harness_is_reported():
    profile = HarnessProfile((sys.executable, "-c", "import sys; print('broken', file=sys.stderr); sys.exit(3)"), timeout=2, guix=False)
    request = HarnessRequest(1, "run-crash", "candidate", "/workspace", "hello", "fixture")
    with pytest.raises(HarnessError, match="broken"):
        execute_harness(profile, request)
