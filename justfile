set shell := ["bash", "-euo", "pipefail", "-c"]
set positional-arguments := true

export PATH := env("PATH") + ":/Applications/Docker.app/Contents/Resources/bin"

uv_run := "uv run --frozen"
image := "myjcard-api:local"

default:
    @just --list

hooks: (_require "pre-commit")
    pre-commit install --install-hooks --hook-type pre-commit --hook-type commit-msg

sync: (_require "uv")
    uv sync --frozen

dev: (_require "uv")
    {{ uv_run }} uvicorn app.main:create_app --factory --reload --host 127.0.0.1 --port 8000

test *args: (_require "uv" "docker")
    {{ uv_run }} pytest "$@"

check: lock-check lint typecheck coverage precommit

lock-check: (_require "uv")
    uv lock --check

lint: (_require "uv")
    {{ uv_run }} ruff check .
    {{ uv_run }} ruff format --check .

typecheck: (_require "uv")
    {{ uv_run }} mypy --strict

coverage: (_require "uv" "docker")
    {{ uv_run }} pytest --cov --cov-report=term-missing:skip-covered
    {{ uv_run }} coverage report --include='app/domain/*' --fail-under=95

precommit: (_require "pre-commit")
    pre-commit run --all-files

openapi: (_require "uv")
    {{ uv_run }} python -m app.api.openapi openapi.json

jobs *args: (_require "uv")
    {{ uv_run }} myjcard-jobs "$@"

db-revision message: (_require "uv")
    {{ uv_run }} alembic revision --autogenerate -m "$1"

db-upgrade: (_require "uv")
    {{ uv_run }} alembic upgrade head

db-downgrade: (_require "uv")
    {{ uv_run }} alembic downgrade -1

db-check: (_require "uv")
    {{ uv_run }} alembic check
    [[ "$({{ uv_run }} alembic heads | wc -l | tr -d ' ')" == 1 ]] || { echo "alembic must have exactly one head" >&2; exit 1; }

db-history: (_require "uv")
    {{ uv_run }} alembic history --verbose

image: (_require "docker")
    docker build --tag {{ image }} .

image-check: image
    scripts/image-smoke.sh {{ image }}

_require +tools:
    @for tool in "$@"; do command -v "$tool" >/dev/null || { echo "missing required tool: $tool" >&2; exit 1; }; done
