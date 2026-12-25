import re
import tomllib
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DIGEST = re.compile(r"^FROM \S+:\S+@sha256:[0-9a-f]{64}( AS \w+)?$")


def pyproject() -> dict[str, Any]:
    return tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())


def recipes() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    current: list[str] = []
    for line in (REPO_ROOT / "justfile").read_text().splitlines():
        header = re.match(r"^([a-z][a-z-]*)(?: [^:]*)?:", line)
        if header:
            current = found.setdefault(header.group(1), [line])
        elif line.startswith("    "):
            current.append(line.strip())
    return found


def dockerfile_stages() -> dict[str, list[str]]:
    stages: dict[str, list[str]] = {}
    lines: list[str] = []
    for line in (REPO_ROOT / "Dockerfile").read_text().splitlines():
        if line.startswith("FROM "):
            lines = stages.setdefault(line.rsplit(" ", 1)[-1], [line])
        elif line:
            lines.append(line)
    return stages


def test_ac1_project_is_pinned_to_python_313_with_uv() -> None:
    project = pyproject()

    assert project["project"]["requires-python"] == "==3.13.*"
    assert (REPO_ROOT / ".python-version").read_text().strip() == "3.13"
    uv = project["tool"]["uv"]
    assert uv["required-version"] == ">=0.11"
    assert project["build-system"] == {
        "requires": ["uv_build>=0.11,<0.12"],
        "build-backend": "uv_build",
    }
    assert uv["python-preference"] == "only-managed"
    assert uv["exclude-newer"] == "7 days"
    assert "index" not in uv
    assert project["project"]["scripts"] == {"myjcard-jobs": "app.jobs.cli:app"}


def test_ac1_lockfile_is_committed_and_resolves_only_from_pypi() -> None:
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text())

    sources = {
        package["source"].get("registry")
        for package in lock["package"]
        if "registry" in package["source"]
    }
    assert sources == {"https://pypi.org/simple"}
    assert lock["options"]["exclude-newer-span"] == "P7D"


def test_wp103_hypothesis_is_locked_as_pure_python() -> None:
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text())
    [hypothesis] = [package for package in lock["package"] if package["name"] == "hypothesis"]

    wheels = [wheel["url"].rsplit("/", 1)[-1] for wheel in hypothesis["wheels"]]
    assert wheels == [f"hypothesis-{hypothesis['version']}-py3-none-any.whl"]


def test_ac9_justfile_has_the_recipes_of_the_spec() -> None:
    expected = {
        "sync": "uv sync --frozen",
        "dev": "uvicorn app.main:create_app --factory --reload --host 127.0.0.1 --port 8000",
        "test": "pytest",
        "openapi": "python -m app.api.openapi openapi.json",
        "jobs": "myjcard-jobs",
        "db-revision": "alembic revision --autogenerate -m",
        "db-upgrade": "alembic upgrade head",
        "db-downgrade": "alembic downgrade -1",
        "db-check": "alembic check",
        "db-history": "alembic history --verbose",
        "hooks": "pre-commit install",
    }
    found = recipes()

    for name, command in expected.items():
        assert any(command in line for line in found[name]), name
    assert any("alembic heads" in line and "== 1" in line for line in found["db-check"])


def test_ac11_check_runs_lock_check_ruff_mypy_and_pytest_with_coverage() -> None:
    found = recipes()

    assert found["check"][0] == "check: lock-check lint typecheck coverage precommit"
    assert "db-check" not in found["check"][0]
    assert not any("alembic" in line for line in found["check"])
    assert "uv lock --check" in found["lock-check"]
    assert "{{ uv_run }} ruff check ." in found["lint"]
    assert "{{ uv_run }} ruff format --check ." in found["lint"]
    assert "{{ uv_run }} mypy --strict" in found["typecheck"]
    assert any("pytest --cov" in line for line in found["coverage"])
    assert any("--include='app/domain/*' --fail-under=95" in line for line in found["coverage"])
    assert pyproject()["tool"]["coverage"]["report"]["fail_under"] == 85


def test_ac10_images_are_pinned_by_digest_and_runtime_is_non_root_without_uv() -> None:
    stages = dockerfile_stages()

    assert set(stages) == {"uv", "builder", "runtime"}
    for lines in stages.values():
        assert DIGEST.match(lines[0]), lines[0]
    assert stages["builder"][0].split()[1] == stages["runtime"][0].split()[1]
    runtime = "\n".join(stages["runtime"])
    assert "USER 10001:10001" in runtime
    assert "ffmpeg" in runtime
    assert "uv" not in re.findall(r"\b\w+\b", runtime.replace("uvicorn", ""))
    copied = [line for line in stages["runtime"] if line.startswith("COPY")]
    assert copied == [
        "COPY --from=builder /app/.venv /app/.venv",
        "COPY --from=builder /app/app /app/app",
        "COPY alembic.ini ./",
        "COPY migrations/ migrations/",
    ]
    assert stages["runtime"][-1] == (
        'CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", '
        '"--port", "8000", "--workers", "1", "--timeout-graceful-shutdown", "5"]'
    )


def test_ac10_builder_installs_frozen_without_dev_dependencies() -> None:
    builder = "\n".join(dockerfile_stages()["builder"])

    assert "uv sync --frozen --no-dev --no-install-project" in builder
    assert "uv sync --frozen --no-dev \\" in builder
    assert "UV_PYTHON_DOWNLOADS=never" in builder


def test_ac10_build_context_excludes_everything_but_the_runtime_inputs() -> None:
    lines = (REPO_ROOT / ".dockerignore").read_text().splitlines()

    assert lines[0] == "*"
    assert "!tests/" not in lines
    assert "!.env" not in lines
