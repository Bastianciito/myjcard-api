import os
import shlex
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "image-smoke.sh"
DOCKER = """#!/bin/sh
case "$1 $*" in
  "logs "*) {logs} ;;
  "exec "*" id -u") echo 10001 ;;
  "inspect "*) echo true ;;
  "exec "*zoneinfo*) exit {zones} ;;
esac
"""
JSON_LINE = '{"event": "app.started"}'

ImageCheck = Callable[..., subprocess.CompletedProcess[str]]


@pytest.fixture
def image_check(tmp_path: Path) -> ImageCheck:
    def run(logs: str, zones: int = 0) -> subprocess.CompletedProcess[str]:
        docker = tmp_path / "docker"
        docker.write_text(DOCKER.replace("{logs}", logs).replace("{zones}", str(zones)))
        docker.chmod(0o755)
        return subprocess.run(
            [str(SCRIPT), "image"],
            env=os.environ | {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    return run


def test_ac_wp007_image_check_accepts_a_log_longer_than_a_pipe(
    image_check: ImageCheck, tmp_path: Path
) -> None:
    log = tmp_path / "log"
    log.write_text(f"{JSON_LINE}\n" * 20_000)

    result = image_check(f"exec cat {shlex.quote(str(log))}")

    assert result.returncode == 0, result.stderr[:200]
    assert result.stdout == "image smoke test passed: image\n"


def test_ac_wp007_image_check_accepts_a_log_that_arrives_slowly(image_check: ImageCheck) -> None:
    result = image_check(f"echo '{JSON_LINE}'; sleep 0.5; exec echo '{JSON_LINE}'")

    assert result.returncode == 0, result.stderr
    assert result.stdout == "image smoke test passed: image\n"


@pytest.mark.parametrize(
    ("logs", "message"),
    [
        (f"echo 'plain text'; echo '{JSON_LINE}'", "first log line is not JSON"),
        (f"echo; echo '{JSON_LINE}'", "first log line is not JSON"),
        (f"echo '{JSON_LINE}'; exit 1", "could not read the container log"),
        ("exit 0", "the container log is empty"),
    ],
    ids=["text", "blank_first_line", "logs_fails", "empty"],
)
def test_ac_wp007_image_check_rejects_a_bad_log(
    image_check: ImageCheck, logs: str, message: str
) -> None:
    result = image_check(logs)

    assert result.returncode == 1
    assert f"image smoke test failed: {message}\n" in result.stderr


def test_ac_wp008_image_check_rejects_an_image_without_time_zones(image_check: ImageCheck) -> None:
    result = image_check(f"echo '{JSON_LINE}'", zones=1)

    assert result.returncode == 1
    assert "image smoke test failed: the time zone data is missing" in result.stderr
