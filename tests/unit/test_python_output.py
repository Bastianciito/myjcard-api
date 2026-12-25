import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SETUP = """
import sys, threading, warnings
import asyncpg
from pydantic import BaseModel
from app.infra.observability.logging import LogConfig, configure_logging
configure_logging(LogConfig(service="s", version="1", env="prod", level="info"))
text = "Output" + "Leak"
class Card(BaseModel):
    count: int
def fail():
    try:
        raise asyncpg.DataError(text)
    except asyncpg.DataError as error:
        raise RuntimeError(text) from error
"""
UNCAUGHT = ("process.uncaught_error", "RuntimeError: [REDACTED] SQLSTATE 22000")
SCRIPTS = {
    "uncaught": ("fail()", 1, *UNCAUGHT),
    "thread": ("t = threading.Thread(target=fail); t.start(); t.join()", 0, *UNCAUGHT),
    "warning": (
        "Card.model_construct(count=text).model_dump()",
        0,
        "py.warnings.log",
        "input_value=[REDACTED]",
    ),
}


def run(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", f"{SETUP}\n{script}"],
        env={"PYTHONPATH": str(REPO_ROOT)},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("name", list(SCRIPTS))
def test_ac_wp008_what_python_prints_goes_through_the_masked_log(name: str) -> None:
    script, code, event, shown = SCRIPTS[name]

    result = run(script)

    [line] = [json.loads(line) for line in result.stdout.splitlines()]
    logged: dict[str, Any] = line["extra"]
    assert result.returncode == code
    assert line["event"] == event
    assert shown in "".join(map(str, logged.values()))
    assert "OutputLeak" not in result.stdout
    assert result.stderr == ""


@pytest.mark.parametrize("script", ["sys.exit(3)", "threading.Thread(target=sys.exit).start()"])
def test_ac_wp008_a_normal_exit_is_not_logged(script: str) -> None:
    result = run(script)

    assert (result.stdout, result.stderr) == ("", "")
