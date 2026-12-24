import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from app.api.openapi import export_openapi, render_openapi

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT = REPO_ROOT / "openapi.json"


def test_ac_wp010_the_committed_contract_matches_the_api() -> None:
    committed = json.loads(CONTRACT.read_text(encoding="utf-8"))

    assert committed == json.loads(render_openapi()), "openapi.json is stale: run `just openapi`"


def test_ac_wp010_the_contract_is_openapi_31() -> None:
    assert json.loads(render_openapi())["openapi"].startswith("3.1.")


@pytest.mark.parametrize("hash_seed", ["0", "1", "4242"])
def test_ac_wp010_the_export_is_the_same_in_every_process(tmp_path: Path, hash_seed: str) -> None:
    target = tmp_path / "openapi.json"
    environment = {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(REPO_ROOT),
        "PYTHONHASHSEED": hash_seed,
        "LC_ALL": "C",
        "PYTHONUTF8": "0",
        "PYTHONCOERCECLOCALE": "0",
    }

    subprocess.run(
        [sys.executable, "-m", "app.api.openapi", str(target)],
        cwd=tmp_path,
        env=environment,
        check=True,
    )

    assert target.read_bytes() == render_openapi().encode("utf-8")


def test_ac_wp010_the_export_writes_utf8_with_sorted_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    schema = {"b": "español", "a": {"d": 1, "c": 2}}
    monkeypatch.setattr("fastapi.FastAPI.openapi", lambda _: schema)
    target = tmp_path / "openapi.json"

    export_openapi(target)

    expected = '{\n  "a": {\n    "c": 2,\n    "d": 1\n  },\n  "b": "español"\n}\n'
    assert target.read_bytes() == expected.encode("utf-8")
