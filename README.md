# myjcard-api

HTTP API of myjcard, a personal spaced-repetition web app: notes, cards, FSRS and SM-2 scheduling, image and audio media, and an authenticated REST API. Python 3.13 and FastAPI.

Status: early. It serves `/api/v1/healthz`, `/api/v1/readyz`, the login (`/api/v1/auth/login`, `logout` and `me`), decks, study presets and note types (`/api/v1/decks`, `presets` and `note-types`), notes, cards and search (`/api/v1/notes` and `cards`), and study (`/api/v1/study`), logs JSON lines and answers every error as `application/problem+json`.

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
| `FORWARDED_ALLOW_IPS` | Address of the reverse proxy whose `X-Forwarded-For` is believed. With `MYJCARD_ENV=prod` the HTTP app only starts if it is exactly one IP address, set as an environment variable; `migrate` and the jobs do not need it |
| `MYJCARD_MEDIA_ROOT` | Media directory (required) |
| `MYJCARD_MEDIA_DELIVERY` | `x-accel` (default) or `direct`, which only `local` accepts |
| `MYJCARD_LOG_LEVEL` | `debug`, `info` (default), `warning` or `error` |
| `MYJCARD_SEED_PASSWORD` | Password of the user that `seed-dev` creates, 15 to 128 characters; empty in `.env.example`, so set your own; read only by that command |
| `OTEL_SDK_DISABLED` | `true` disables tracing and metrics; the standard `OTEL_EXPORTER_OTLP_*` variables configure the OTLP gRPC exporter |

## The user

There is one user. These commands of `myjcard-jobs` ask for everything in the terminal and never take a password as an argument or variable:

| Command | Does |
|---------|------|
| `just jobs create-user` | Creates the user with the default preset and the five starting note types; fails if there is one. The time zone is a current name of `zone.tab`, such as `America/Santiago` |
| `just jobs set-password` | Changes the password and closes every session |
| `just jobs purge-sessions` | Deletes ended sessions and old entries of the access log; needs no terminal |
| `just jobs seed-dev` | Only with `MYJCARD_ENV=local`: creates `dev@localhost` with `MYJCARD_SEED_PASSWORD`, or uses the user that exists (then no password is needed), and the deck `Ejemplo::Japonés` with a few notes without images or audio; if that deck has cards, it changes nothing |

In production: `docker compose exec api myjcard-jobs create-user`.

## Decks, presets and note types

- Lists take `?cursor=&limit=` (1 to 200, 50 by default), go by id and answer `next_cursor`. There is no `GET /presets/{id}`: `version` comes with the list.
- `GET /decks/stats` gives the counters of every deck at once, without pages; `GET /decks/{id}/stats` those of one.
- `GET /note-types` gives the fields of each type; templates and CSS come with `GET /note-types/{id}`.
- A user has at most 1,000 decks, 100 note types and 100 presets, the starting ones included.
- A `PATCH` needs `If-Match` with the `ETag` of the resource, which is its `version` in quotes (also with the `-gzip` or `-zstd` that the proxy adds when it compresses), or `*`; another value gives 412 and none 422. It changes only what is sent.
- A change that reads and writes several rows locks first: decks, new presets and new note types lock the row of the user; changes of a preset or note type lock their own row. Each step that waits for a lock waits at most 5 s and then gives 409 `conflict`, so a change with two such steps can wait up to 10 s. The database keeps the rest: `services/refusing.py` turns its refusals into 409 or 422.

## Notes, cards and search

- `POST /decks/{id}/notes` sends every field of the note type by its name; `PATCH /notes/{id}` sends only the ones that change. Text is stored as written, with `\n` line breaks.
- The first field may not repeat in another note of the same type (409 `duplicate_note`) unless the type allows duplicates.
- A note has at most 100 cards and 50 tags. A change that would leave an existing card without front gives 422 `edit_empties_card`, with one entry per card; with `delete_cards: true` those cards and their history are deleted.
- A note is rendered without a database connection; if its type or the note changes meanwhile, it is rendered again, at most 3 times, then 409 `conflict`.
- `PATCH /cards/{id}` suspends, buries until the next study day, moves or resets a card. It needs the `version` of the card, which comes with its note.
- `GET /notes?q=` takes words, `deck:`, `tag:`, `note:`, `is:new`, `is:due`, `is:suspended`, `has:image`, `has:audio` and `prop:lapses>3`, with `-` to negate and quotes to join words.
- A search takes at most 3 s (422 `search_too_slow`) and one user runs two at a time; the next one waits up to 3 s, then 409 `conflict`.
- A read with the session cookie from another site (`Sec-Fetch-Site` `cross-site` or `same-site`) gives 403 `origin_rejected`.
- A change of a template or field name of a type with notes tries every note first, without locking; it takes at most 60 s (422 `note_type_too_large`) and one runs at a time.

## Study

- `GET /study/decks/{deck_id}/next` returns up to `limit` cards (20 unless asked, at most 50) with both sides, the CSS, the audio of each side, the seconds that each of the four answers would give and the counters of the deck. The batch also ends before its HTML and CSS pass 2,000,000 characters.
- `POST /study/reviews` sends the `version` of the card as `card_version`: a card that was answered, moved, suspended, buried or reset since it was read is 409 `card_changed`. A repeat with the same `client_review_id` answers as the first time.
- `POST /study/undo` takes back one answer of the current study day per call, and never one given before the card was reset.

An answer must take under 150 ms at the 95th percentile with 100,000 cards. Times depend on the machine and on what else it runs, so the test suite only fails over 1 s. To measure against the target on an idle machine, run `STUDY_P95_BUDGET_MS=150 uv run pytest tests/integration/test_study_speed.py -s`.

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
- The database repeats the limits that a column can hold (`app/infra/db/study_models.py`). `alembic check` does not compare CHECK constraints, so a test compares the whole schema that the migrations build with the one that the models declare.
- The starting preset and note types live in `app/domain/starting_content.py`. The migration that gives them to an existing user keeps its own copy, and a test checks that both are equal. A change of these texts needs a new migration, never an edit of a released one, and then that test has to take the new migration into account.
- Every route uses `SecuredRoute` as `route_class`, which checks the session, the origin and the CSRF token before it reads the body, and declares `require_scope(...)` or `WebAccess`. A test fails otherwise. It also declares the 400, 401 and 403 that this adds. A body over 1 MB gives 413; a subclass can change `max_body_bytes`.
- Attempt limits and wait times live in memory, so there is one worker. The networks of past logins, which keep a share of the password checks, are read again from `audit_log` after a restart.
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
- `hypothesis` stays at 6.155.7, its last pure-Python version, because the compiled module of later versions cannot be matched to the official source, so close the pull request that Dependabot opens to update it. An update that fixes a vulnerability is not closed like that: it is weighed case by case.

## Contributing

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org). Secrets never enter the repository: `gitleaks` scans every commit.

## License

Licensed under the [GNU Affero General Public License v3.0](LICENSE).
