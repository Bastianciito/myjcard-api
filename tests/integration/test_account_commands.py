import asyncio
import json
import os
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.integration.accounts import delete_accounts
from tests.integration.conftest import REPO_ROOT, DatabaseServer
from tests.integration.test_migrations import fetch
from tests.integration.test_server import server_environment

COMMAND = [sys.executable, "-c", "from app.jobs.cli import app; app()"]
TERMINAL = "import pty, os, sys; sys.exit(os.waitstatus_to_exitcode(pty.spawn(sys.argv[1:])))"
PLANTED = "CommandLeak1 long enough"
NEW_USER = [
    ("Username: ", "Bastián"),
    ("America/Santiago: ", "America/Santiago"),
    ("Password: ", PLANTED),
    ("Repeat the password: ", PLANTED),
]


@pytest.fixture
def environment(migrated_database: DatabaseServer) -> Iterator[dict[str, str]]:
    owner = migrated_database.url("myjcard_owner")
    asyncio.run(delete_accounts(owner))
    environment = server_environment(MYJCARD_DATABASE_URL=migrated_database.url("myjcard_app"))
    for name in ("MYJCARD_PUBLIC_ORIGIN", "MYJCARD_MEDIA_ROOT", "MYJCARD_MEDIA_DELIVERY"):
        del environment[name]
    yield environment | {
        "PYTHONPATH": str(REPO_ROOT),
        "MYJCARD_ENV": "prod",
        "MYJCARD_LOG_LEVEL": "info",
        "LC_ALL": "C.UTF-8",
    }
    asyncio.run(delete_accounts(owner))


def in_terminal(
    command: str, answers: list[tuple[str, str]], environment: dict[str, str], cwd: Path
) -> tuple[int, str]:
    process = subprocess.Popen(
        [sys.executable, "-c", TERMINAL, *COMMAND, command],
        env=environment,
        cwd=cwd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    assert process.stdin is not None
    assert process.stdout is not None
    shown = b""
    seen = 0
    for prompt, answer in answers:
        while prompt.encode() not in shown[seen:]:
            piece = os.read(process.stdout.fileno(), 4096)
            assert piece, shown
            shown += piece
        seen = len(shown)
        process.stdin.write(f"{answer}\n".encode())
        process.stdin.flush()
    rest, _ = process.communicate(timeout=60)
    return process.returncode, (shown + rest).decode()


def test_ac_wp008_the_commands_create_the_only_user_and_change_its_password(
    environment: dict[str, str], migrated_database: DatabaseServer, tmp_path: Path
) -> None:
    code, shown = in_terminal("create-user", NEW_USER, environment, tmp_path)
    assert (code, "user created" in shown) == (0, True), shown

    code, again = in_terminal("create-user", [], environment, tmp_path)
    assert (code, "there is already a user" in again) == (1, True), again

    answers = [("Password: ", f"{PLANTED} 2"), ("Repeat the password: ", f"{PLANTED} 2")]
    code, changed = in_terminal("set-password", answers, environment, tmp_path)
    assert (code, "password changed" in changed) == (0, True), changed

    assert "CommandLeak1" not in shown + again + changed
    url = migrated_database.url("myjcard_app")
    assert fetch(url, "SELECT username::text, timezone FROM app.users") == [
        ("Bastián", "America/Santiago")
    ]
    started = (
        "SELECT (SELECT count(*) FROM app.deck_presets), (SELECT count(*) FROM app.note_types)"
    )
    assert fetch(url, started) == [(1, 5)]
    assert fetch(url, "SELECT event, ip FROM app.audit_log ORDER BY id") == [
        ("user.created", None),
        ("password.changed", None),
    ]


@pytest.mark.parametrize(
    ("answers", "message"),
    [
        ([("Username: ", " ")], "outer spaces"),
        ([NEW_USER[0], ("America/Santiago: ", "America/Buenos_Aires")], "use the current one"),
        ([*NEW_USER[:2], ("Password: ", "short")], "15 to 128 characters"),
        ([*NEW_USER[:3], ("Repeat the password: ", f"{PLANTED} 2")], "are different"),
    ],
)
def test_ac_wp008_create_user_refuses_a_bad_answer(
    answers: list[tuple[str, str]],
    message: str,
    environment: dict[str, str],
    migrated_database: DatabaseServer,
    tmp_path: Path,
) -> None:
    code, shown = in_terminal("create-user", answers, environment, tmp_path)

    assert (code, message in shown) == (1, True), shown
    assert "CommandLeak1" not in shown
    assert fetch(migrated_database.url("myjcard_app"), "SELECT 1 FROM app.users") == []


def run(
    command: list[str], environment: dict[str, str], cwd: Path
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*COMMAND, *command],
        env=environment,
        cwd=cwd,
        input=f"{PLANTED}\n" * 4,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("command", ["create-user", "set-password"])
def test_ac_wp008_the_account_commands_need_a_terminal_and_take_no_password(
    command: str, environment: dict[str, str], tmp_path: Path
) -> None:
    piped = run([command], environment | {"MYJCARD_PASSWORD": PLANTED}, tmp_path)
    assert (piped.returncode, "needs a terminal" in piped.stderr) == (1, True)

    argument = run([command, "--password", PLANTED], environment, tmp_path)
    assert argument.returncode == 2
    assert "CommandLeak1" not in piped.stderr + piped.stdout + argument.stderr + argument.stdout


def test_ac_wp008_set_password_needs_a_user(environment: dict[str, str], tmp_path: Path) -> None:
    code, shown = in_terminal("set-password", [], environment, tmp_path)

    assert (code, "run create-user" in shown) == (1, True), shown


def test_ac_wp008_purge_sessions_is_a_command(environment: dict[str, str], tmp_path: Path) -> None:
    result = run(["purge-sessions"], environment, tmp_path)

    assert (result.returncode, result.stdout) == (0, ""), result.stderr
    [line] = [json.loads(line) for line in result.stderr.splitlines()]
    assert (line["event"], line["extra"]) == ("auth.purged", {"opened": 0, "audited": 0})


def test_ac_wp008_a_command_never_waits_for_the_collector(
    environment: dict[str, str], tmp_path: Path
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as silent:
        endpoint = f"http://127.0.0.1:{silent.getsockname()[1]}"
        telemetry = {"OTEL_SDK_DISABLED": "false", "OTEL_EXPORTER_OTLP_ENDPOINT": endpoint}
        result = run(["purge-sessions"], environment | telemetry, tmp_path)
        silent.setblocking(False)  # noqa: FBT003
        with pytest.raises(BlockingIOError):
            silent.accept()

    assert result.returncode == 0


def test_ac_wp008_a_command_that_breaks_logs_no_driver_text(
    environment: dict[str, str], tmp_path: Path
) -> None:
    broken = environment | {
        "MYJCARD_DATABASE_URL": environment["MYJCARD_DATABASE_URL"].replace("_app:", "_ro:")
    }
    result = run(["purge-sessions"], broken, tmp_path)

    assert result.returncode == 1
    [line] = [json.loads(line) for line in result.stderr.splitlines()]
    assert line["event"] == "process.uncaught_error"
    assert "SQLSTATE 28P01" in line["extra"]["exception"]
    assert "myjcard_ro" not in result.stderr
