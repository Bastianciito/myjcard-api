import json
from pathlib import Path

from app.api.openapi import export_openapi
from app.jobs.cli import app
from app.main import build_api
from typer.testing import CliRunner


def test_ac9_jobs_entry_point_is_a_typer_app_with_help() -> None:
    result = CliRunner().invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "myjcard-jobs" in result.output


def test_ac9_openapi_export_writes_the_schema_without_a_server(tmp_path: Path) -> None:
    target = tmp_path / "openapi.json"

    export_openapi(target)

    assert json.loads(target.read_text()) == build_api().openapi()
    assert target.read_text().endswith("\n")
