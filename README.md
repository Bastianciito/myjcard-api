# myjcard-api

HTTP API of myjcard, a personal spaced-repetition web app: notes, cards, FSRS and SM-2 scheduling, image and audio media, and an authenticated REST API. Python 3.13 and FastAPI.

Status: skeleton, no application code yet.

## Development

Requirements: `git`, [`just`](https://just.systems) and [`pre-commit`](https://pre-commit.com).

```sh
just hooks
just check
```

`just hooks` installs the `pre-commit` and `commit-msg` git hooks. `just check` runs every local gate.

## Contributing

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org). Secrets never enter the repository: `gitleaks` scans every commit.

## License

Licensed under the [GNU Affero General Public License v3.0](LICENSE).
