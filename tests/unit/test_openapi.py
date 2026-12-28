import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from app.api.openapi import export_openapi, render_openapi
from app.api.problems import ContractError, ProblemAPI, problem_responses
from app.api.v1.params import EntityId
from pydantic import create_model

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT = REPO_ROOT / "openapi.json"
METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
PROBLEM_CONTENT = {"application/problem+json": {"schema": {"$ref": "#/components/schemas/Problem"}}}


def error_responses(schema: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    for path, item in schema["paths"].items():
        for method in METHODS & item.keys():
            for status, response in item[method]["responses"].items():
                if not status.startswith(("1", "2", "3")):
                    yield f"{method} {path} {status}", response


def errors_without_problem(schema: dict[str, Any]) -> list[str]:
    return [
        name
        for name, response in error_responses(schema)
        if response.get("content") != PROBLEM_CONTENT
    ]


def references(node: object) -> Iterator[str]:
    if isinstance(node, dict):
        if isinstance(node.get("$ref"), str):
            yield node["$ref"]
        for value in node.values():
            yield from references(value)
    elif isinstance(node, list):
        for value in node:
            yield from references(value)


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
    monkeypatch.setattr(
        "app.api.openapi.build_api", lambda: SimpleNamespace(openapi=lambda: schema)
    )
    target = tmp_path / "openapi.json"

    export_openapi(target)

    expected = '{\n  "a": {\n    "c": 2,\n    "d": 1\n  },\n  "b": "español"\n}\n'
    assert target.read_bytes() == expected.encode("utf-8")


def test_ac_wp010_every_error_of_the_contract_is_a_problem() -> None:
    schema = json.loads(render_openapi())

    assert "get /api/v1/readyz 503" in dict(error_responses(schema))
    assert errors_without_problem(schema) == [], "declare errors with problem_responses()"


def test_ac_wp010_every_reference_of_the_contract_resolves() -> None:
    schema = json.loads(render_openapi())
    components = {f"#/components/schemas/{name}" for name in schema["components"]["schemas"]}

    assert set(references(schema)) <= components


def test_ac_wp010_the_default_validation_error_of_fastapi_is_caught() -> None:
    api = ProblemAPI()

    @api.get("/undeclared/{entity_id}")
    async def undeclared(entity_id: EntityId) -> None: ...

    @api.get("/declared/{entity_id}", responses=problem_responses(404, 422))
    async def declared(entity_id: EntityId) -> None: ...

    schema = api.openapi()

    assert {name for name, _ in error_responses(schema)} == {
        "get /undeclared/{entity_id} 422",
        "get /declared/{entity_id} 404",
        "get /declared/{entity_id} 422",
    }
    assert errors_without_problem(schema) == ["get /undeclared/{entity_id} 422"]


def test_ac_wp010_problem_fields_that_may_be_absent_have_no_default() -> None:
    problem = json.loads(render_openapi())["components"]["schemas"]["Problem"]

    assert problem["required"] == ["title", "status", "code"]
    defaults = {
        name: field["default"]
        for name, field in problem["properties"].items()
        if "default" in field
    }
    assert defaults == {"type": "about:blank"}


@pytest.mark.parametrize("name", ["Problem", "FieldError"])
def test_ac_wp008_another_model_with_the_name_of_an_error_model_is_refused(name: str) -> None:
    api = ProblemAPI()
    clashing = create_model(name, reason=(str, ...))

    @api.get("/clash", response_model=clashing)
    async def clash() -> None: ...

    with pytest.raises(ContractError, match=f"another model is named {name}"):
        api.openapi()


def test_ac_wp008_the_contract_can_be_built_more_than_once() -> None:
    api = ProblemAPI()

    assert api.openapi() == api.openapi()


def test_ac_wp008_non_ascii_text_is_exported_as_utf8_in_an_ascii_locale(tmp_path: Path) -> None:
    script = (
        "from types import SimpleNamespace\n"
        "from pathlib import Path\n"
        "from app.api import openapi\n"
        "schema = {'info': {'title': 'espa\\u00f1ol \\u732b'}}\n"
        "openapi.build_api = lambda: SimpleNamespace(openapi=lambda: schema)\n"
        "openapi.export_openapi(Path('openapi.json'))\n"
    )
    environment = {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(REPO_ROOT),
        "LC_ALL": "C",
        "PYTHONUTF8": "0",
        "PYTHONCOERCECLOCALE": "0",
        "PYTHONWARNDEFAULTENCODING": "1",
    }

    result = subprocess.run(
        [sys.executable, "-W", "error::EncodingWarning:app.api.openapi", "-c", script],
        cwd=tmp_path,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )

    exported = (tmp_path / "openapi.json").read_bytes()
    assert "español 猫".encode() in exported
    assert "EncodingWarning" not in result.stderr


def test_wp108_card_state_and_delete_confirmation_contract() -> None:
    models = json.loads(render_openapi())["components"]["schemas"]
    for name in ("CardDetail", "StudyCard", "ScheduledCard"):
        assert "buried" in models[name]["required"]
        assert models[name]["properties"]["buried"]["type"] == "boolean"
    deletion = models["NoteUpdate"]["properties"]["delete_cards"]
    assert deletion["type"] == "array"
    assert deletion["items"]["format"] == "uuid"
