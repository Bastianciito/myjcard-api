# myjcard-api

HTTP API of myjcard, a personal spaced-repetition web app: notes, cards, FSRS and SM-2 scheduling, image and audio media, and an authenticated REST API. Python 3.13 and FastAPI.

Status: skeleton. It serves `/api/v1/healthz` and `/api/v1/readyz`, logs JSON lines, answers every error as `application/problem+json`, and ships Alembic with an empty baseline revision.

## Requirements

- [`uv`](https://docs.astral.sh/uv/) 0.11 or newer (it builds the project with its own backend). It installs Python 3.13 itself (`uv python install 3.13`); the system Python is never used.
- [`just`](https://just.systems) 1.30 or newer.
- [`pre-commit`](https://pre-commit.com) (`uv tool install pre-commit`).
- Docker (Docker Desktop or OrbStack) for the integration tests and the image. On macOS the recipes add `/Applications/Docker.app/Contents/Resources/bin` to `PATH`, and the tests use `~/.docker/run/docker.sock` when `/var/run/docker.sock` is absent.
- The `myjcard-db` test image. Until it is published, build it with `just check` in `myjcard-db`; it is tagged `myjcard-db:test`. Set `MYJCARD_TEST_DB_IMAGE` to use another tag. The integration tests fail, never skip, when the image is missing.

## Development

```sh
cp .env.example .env
just sync
just hooks
just dev
```

`just dev` serves the API on `http://127.0.0.1:8000` with reload. `.env` is ignored by Git; `.env.example` holds only local development values that match `myjcard-db/.env.example`. In production every secret is read from a file in `/run/secrets` named after its variable, for example `/run/secrets/MYJCARD_DATABASE_URL`. A missing or invalid variable stops the process at startup, and the error names the variable without printing its value.

| Variable | Use |
|----------|-----|
| `MYJCARD_ENV` | `local`, `ci` or `prod` (required) |
| `MYJCARD_DATABASE_URL` | `postgresql+asyncpg://` URL of role `myjcard_app` (required) |
| `MYJCARD_MIGRATIONS_DATABASE_URL` | `postgresql+asyncpg://` URL of role `myjcard_owner`, read only by Alembic |
| `MYJCARD_PUBLIC_ORIGIN` | Public `https` origin, without path (required) |
| `MYJCARD_MEDIA_ROOT` | Media directory (required) |
| `MYJCARD_MEDIA_DELIVERY` | `x-accel` (default) or `direct`, which only `local` accepts |
| `MYJCARD_LOG_LEVEL` | `debug`, `info` (default), `warning` or `error` |
| `OTEL_SDK_DISABLED` | `true` disables tracing and metrics; the standard `OTEL_EXPORTER_OTLP_*` variables configure the OTLP gRPC exporter |

## Recipes

| Recipe | Does |
|--------|------|
| `just sync` | `uv sync --frozen` |
| `just dev` | uvicorn with reload on `127.0.0.1:8000` |
| `just test [args]` | pytest, unit and integration |
| `just check` | `uv lock --check`, ruff (lint, `ERA001`, format), mypy strict, pytest with coverage (85 % overall, 95 % for `app/domain`; it fails if `openapi.json` is stale), pre-commit hooks |
| `just openapi` | Writes the API contract to `openapi.json` without starting a server |
| `just jobs <cmd>` | Runs `myjcard-jobs` |
| `just db-revision "msg"` | Autogenerates a revision draft; review it by hand |
| `just db-upgrade` · `just db-downgrade` | `alembic upgrade head` · `alembic downgrade -1` |
| `just db-check` | `alembic check` and a single head |
| `just db-history` | `alembic history --verbose` |
| `just image` · `just image-check` | Builds `myjcard-api:local` · runs it read-only as uid 10001, probes `/api/v1/healthz` and fails if the image has no time zone data or holds `pip`, `apt`, `dpkg`, `su`, a setuid or setgid bit, a file capability or a world-writable file |

The `db-*` recipes use `MYJCARD_MIGRATIONS_DATABASE_URL` against the local Postgres of `myjcard-db`. `just check` never touches that Postgres: the tests start their own ephemeral `myjcard-db` container, bound to `127.0.0.1`, and remove it afterwards.

## Conventions

- Layers: `app/api` (routers) calls `app/services` (use cases), which call `app/domain` (pure, no I/O) and `app/infra` (database, observability). A test enforces the import rules. A router gets its database session from the `Session` dependency; the service commits, and whatever is not committed is rolled back.
- Integration tests take the app from the `database_app` fixture: everything it commits is rolled back at the end of the test. All its sessions share one connection, so a test with concurrent requests needs a normal app and has to clean up.
- Once a request is authenticated, `bind_principal` of `app/api/context.py` puts the user in every log line. It is the only way: a `principal` passed as text is treated as untrusted. Logs keep only the class, SQLSTATE and constraint of a database error, and never request headers.
- Errors are RFC 9457 `application/problem+json` with a stable `code`. `instance` is `urn:uuid:<request id>`, and every response carries the same id in `X-Request-ID`. Declare every error of an endpoint with `responses=problem_responses(404, 422)`; an endpoint with inputs always needs 422, and a test fails without it.
- `openapi.json` is the contract that `myjcard-web` generates its types from. After changing an endpoint, a model or FastAPI, run `just openapi` and commit the file. If it conflicts in a merge, run the recipe again instead of editing it.
- Values that reach SQL arrive typed: declare path and query parameters with `app/api/v1/params.py` types or Pydantic models, so a malformed UUID or integer is a 422 before any database call. Postgres logs a value that fails type input, so raw client text is never bound to a non-text column.
- Code and configuration carry no comments or docstrings; OpenAPI texts go in `summary=` and `description=`. The `no-comments` hook of [`myjcard-ci`](https://github.com/Bastianciito/myjcard-ci) fails on any other comment than a one-line `noqa` or `type: ignore` pragma or the version next to a pinned SHA.

## CI and releases

- Every pull request runs the shared gates of `myjcard-ci` (`.github/workflows/ci.yml`) and builds, tests and scans the image. The gate runs `just check` against the `myjcard-db` image.
- `release-please` keeps a release pull request open on `main`. Merging it creates the tag and publishes the signed image. It writes the version to `pyproject.toml`, `uv.lock` and `openapi.json`.
- A change of the image or of the code it runs needs a commit type that releases: `feat`, `fix`, `perf`, `deps`, `refactor`, `build` or `revert`.
- Dependabot proposes updates once they are 7 days old. Nothing merges on its own. Before merging a pull request that moves the `myjcard-ci` hook, look at the changes of that repository, because hooks run on your machine.
- `hypothesis` stays at 6.155.7, its last pure-Python version, because the compiled module of later versions cannot be matched to the official source, so close the pull request that Dependabot opens to update it.

## Contributing

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org). Secrets never enter the repository: `gitleaks` scans every commit.

## License

Licensed under the [GNU Affero General Public License v3.0](LICENSE).
