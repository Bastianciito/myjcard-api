import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from app.infra.observability.telemetry import SHUTDOWN_SECONDS

from tests.conftest import LOCAL_ENVIRONMENT
from tests.support.telemetry_stop import SPANS_OF_SEVERAL_BATCHES

REPO_ROOT = Path(__file__).resolve().parents[2]


def stop_telemetry(case: str, tmp_path: Path) -> dict[str, Any]:
    clean = {name: value for name, value in os.environ.items() if not name.startswith("OTEL_")}
    result = subprocess.run(
        [sys.executable, "-m", "tests.support.telemetry_stop", case],
        cwd=tmp_path,
        env=clean
        | LOCAL_ENVIRONMENT
        | {"OTEL_SDK_DISABLED": "false", "PYTHONPATH": str(REPO_ROOT)},
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    ended_at = time.time()
    assert result.returncode == 0, result.stderr
    found: dict[str, Any] = json.loads(result.stdout.splitlines()[-1])
    return found | {"exit": ended_at - found["stopped_at"]}


@pytest.mark.parametrize("case", ["silent", "closed"])
def test_ac_wp008_telemetry_stops_in_three_seconds_without_a_collector(
    case: str, tmp_path: Path
) -> None:
    found = stop_telemetry(case, tmp_path)

    assert SHUTDOWN_SECONDS == 3
    assert found["elapsed"] < 4
    assert found["exit"] < 5


def test_ac_wp008_the_last_spans_and_metrics_reach_a_working_collector(tmp_path: Path) -> None:
    found = stop_telemetry("working", tmp_path)

    assert found["spans"] == SPANS_OF_SEVERAL_BATCHES
    assert "last.count" in found["metrics"]
    assert found["elapsed"] < SHUTDOWN_SECONDS


def test_ac_wp008_a_normal_export_is_still_retried(tmp_path: Path) -> None:
    found = stop_telemetry("retried", tmp_path)

    assert found["before_the_stop"] == SPANS_OF_SEVERAL_BATCHES
