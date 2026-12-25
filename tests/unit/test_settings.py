from pathlib import Path

import pytest
from app.config import (
    MigrationSettings,
    Settings,
    SettingsError,
    load_job_settings,
    load_migration_settings,
    load_settings,
)
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_ac3_settings_read_every_variable_of_the_local_example(local_environment: Path) -> None:
    settings = load_settings(secrets_dir=local_environment / "absent")

    assert settings.env == "local"
    assert settings.database_url.get_secret_value().startswith("postgresql+asyncpg://myjcard_app:")
    assert settings.public_origin == "https://localhost:3000"
    assert settings.media_root == Path("./var/media")
    assert settings.media_delivery == "direct"
    assert settings.log_level == "debug"
    assert settings.otel_sdk_disabled is True


@pytest.mark.parametrize(
    "variable",
    ["MYJCARD_ENV", "MYJCARD_DATABASE_URL", "MYJCARD_PUBLIC_ORIGIN", "MYJCARD_MEDIA_ROOT"],
)
def test_ac3_missing_required_variable_stops_startup(
    local_environment: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.delenv(variable)

    with pytest.raises(SettingsError) as raised:
        load_settings(secrets_dir=local_environment / "absent")

    assert variable in str(raised.value)
    assert "missing" in str(raised.value)


def test_ac3_settings_error_never_reveals_values(
    local_environment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MYJCARD_PUBLIC_ORIGIN")
    monkeypatch.setenv("MYJCARD_DATABASE_URL", "mysql://myjcard_app:s3cr3t-value@db/myjcard")

    with pytest.raises(SettingsError) as raised:
        load_settings(secrets_dir=local_environment / "absent")

    message = str(raised.value)
    assert "s3cr3t-value" not in message
    assert "MYJCARD_DATABASE_URL" in message
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__ is True


def test_ac3_settings_repr_hides_database_password(settings: Settings) -> None:
    assert "dev_app" not in repr(settings)
    assert "dev_app" not in str(settings.model_dump())


def test_ac3_direct_media_delivery_is_refused_outside_local(
    local_environment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MYJCARD_ENV", "prod")

    with pytest.raises(SettingsError) as raised:
        load_settings(secrets_dir=local_environment / "absent")

    assert "MYJCARD_MEDIA_DELIVERY" in str(raised.value)


def test_ac3_media_delivery_defaults_to_x_accel(
    local_environment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MYJCARD_MEDIA_DELIVERY")
    monkeypatch.setenv("MYJCARD_ENV", "prod")

    settings = load_settings(secrets_dir=local_environment / "absent")

    assert settings.media_delivery == "x-accel"
    assert settings.log_level == "debug"


@pytest.mark.parametrize(
    "origin",
    [
        "http://localhost:3000",
        "https://localhost:3000/app",
        "https://",
        "localhost:3000",
        "https://user:S3cretPw@localhost:3000",
        "https://user@localhost:3000",
        "https://localhost:3000?x=1",
    ],
)
def test_ac3_public_origin_must_be_a_bare_https_origin(
    local_environment: Path, monkeypatch: pytest.MonkeyPatch, origin: str
) -> None:
    monkeypatch.setenv("MYJCARD_PUBLIC_ORIGIN", origin)

    with pytest.raises(SettingsError) as raised:
        load_settings(secrets_dir=local_environment / "absent")

    assert "MYJCARD_PUBLIC_ORIGIN" in str(raised.value)
    assert "S3cretPw" not in str(raised.value)


@pytest.mark.parametrize(
    "origin",
    [
        "https://Cards.example",
        "HTTPS://cards.example",
        "https://cards.example:443",
        "https://cards.example:",
        "https://cards.example:03000",
        "https://cards.example:port",
        "https://ñandú.example",
        "https://cards.example ",
    ],
)
def test_ac_wp008_an_origin_that_no_browser_sends_is_refused_at_start(
    local_environment: Path, monkeypatch: pytest.MonkeyPatch, origin: str
) -> None:
    monkeypatch.setenv("MYJCARD_PUBLIC_ORIGIN", origin)

    with pytest.raises(SettingsError, match="as browsers send it: lower case, without port 443"):
        load_settings(secrets_dir=local_environment / "absent")


@pytest.mark.parametrize(
    "origin",
    ["https://cards.example", "https://cards.example:8443", "https://[::1]:3000"],
)
def test_ac_wp008_an_origin_as_browsers_send_it_is_accepted(
    local_environment: Path, monkeypatch: pytest.MonkeyPatch, origin: str
) -> None:
    monkeypatch.setenv("MYJCARD_PUBLIC_ORIGIN", origin)

    assert load_settings(secrets_dir=local_environment / "absent").public_origin == origin


def test_ac3_database_url_must_use_asyncpg(
    local_environment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MYJCARD_DATABASE_URL", "postgresql://myjcard_app:dev_app@db/myjcard")

    with pytest.raises(SettingsError) as raised:
        load_settings(secrets_dir=local_environment / "absent")

    assert "MYJCARD_DATABASE_URL" in str(raised.value)
    assert "dev_app" not in str(raised.value)


def test_ac3_production_secrets_are_read_from_secrets_dir(
    local_environment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MYJCARD_DATABASE_URL")
    secrets = local_environment / "secrets"
    secrets.mkdir()
    (secrets / "MYJCARD_DATABASE_URL").write_text(
        "postgresql+asyncpg://myjcard_app:from_file@postgres:5432/myjcard"
    )

    settings = load_settings(secrets_dir=secrets)

    assert settings.database_url.get_secret_value().endswith("from_file@postgres:5432/myjcard")


def test_ac3_local_dotenv_file_is_read(isolated_environment: Path) -> None:
    lines = [
        "MYJCARD_ENV=local",
        "MYJCARD_DATABASE_URL=postgresql+asyncpg://myjcard_app:dev_app@127.0.0.1:5432/myjcard",
        "MYJCARD_PUBLIC_ORIGIN=https://localhost:3000",
        "MYJCARD_MEDIA_ROOT=./var/media",
    ]
    (isolated_environment / ".env").write_text("\n".join(lines) + "\n")

    settings = load_settings(secrets_dir=isolated_environment / "absent")

    assert settings.env == "local"
    assert settings.media_delivery == "x-accel"
    assert settings.otel_sdk_disabled is False


def test_ac3_env_example_holds_the_local_values_of_the_spec() -> None:
    lines = (REPO_ROOT / ".env.example").read_text().splitlines()
    values = dict(line.split("=", 1) for line in lines if line)

    assert values == {
        "MYJCARD_ENV": "local",
        "MYJCARD_DATABASE_URL": ("postgresql+asyncpg://myjcard_app:dev_app@127.0.0.1:5432/myjcard"),
        "MYJCARD_MIGRATIONS_DATABASE_URL": (
            "postgresql+asyncpg://myjcard_owner:dev_owner@127.0.0.1:5432/myjcard"
        ),
        "MYJCARD_PUBLIC_ORIGIN": "https://localhost:3000",
        "MYJCARD_MEDIA_ROOT": "./var/media",
        "MYJCARD_MEDIA_DELIVERY": "direct",
        "MYJCARD_LOG_LEVEL": "debug",
        "OTEL_SDK_DISABLED": "true",
        "MYJCARD_SEED_PASSWORD": "local-dev-password-only",
    }


def test_ac3_env_file_is_ignored_by_git() -> None:
    patterns = (REPO_ROOT / ".gitignore").read_text().splitlines()

    assert ".env" in patterns
    assert "!.env.example" in patterns


def test_ac3_migration_settings_do_not_need_the_app_variables(
    isolated_environment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MYJCARD_ENV", "prod")
    monkeypatch.setenv(
        "MYJCARD_MIGRATIONS_DATABASE_URL",
        "postgresql+asyncpg://myjcard_owner:dev_owner@127.0.0.1:5432/myjcard",
    )

    settings = load_migration_settings(secrets_dir=isolated_environment / "absent")

    assert isinstance(settings, MigrationSettings)
    assert settings.migrations_database_url.get_secret_value().endswith("@127.0.0.1:5432/myjcard")
    assert settings.env == "prod"
    assert settings.log_level == "info"


def test_ac3_migration_settings_fail_without_the_migrations_url(
    isolated_environment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MYJCARD_ENV", "local")
    monkeypatch.setenv(
        "MYJCARD_DATABASE_URL", "postgresql+asyncpg://myjcard_app:dev_app@127.0.0.1/myjcard"
    )

    with pytest.raises(SettingsError) as raised:
        load_migration_settings(secrets_dir=isolated_environment / "absent")

    assert "MYJCARD_MIGRATIONS_DATABASE_URL (missing)" in str(raised.value)


@pytest.mark.parametrize(
    "value",
    [None, "", "*", "caddy", "10.0.0.0/8", "10.0.0.2,10.0.0.3", " 10.0.0.2", "0.0.0.0"],  # noqa: S104
)
def test_ac_wp008_the_http_app_needs_one_proxy_address_in_production(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    production = settings.model_copy(update={"env": "prod", "media_delivery": "x-accel"})
    if value is not None:
        monkeypatch.setenv("FORWARDED_ALLOW_IPS", value)

    with pytest.raises(SettingsError, match="FORWARDED_ALLOW_IPS"):
        create_app(production)

    assert create_app(settings).state.settings.env == "local"


@pytest.mark.parametrize("value", ["172.20.0.2", "fd00::2"])
def test_ac_wp008_the_http_app_starts_with_one_proxy_address(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", value)

    app = create_app(settings.model_copy(update={"env": "prod"}))

    assert app.state.settings.env == "prod"


def test_ac_wp008_jobs_and_migrations_do_not_need_the_proxy_address(
    local_environment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MYJCARD_ENV", "prod")
    monkeypatch.setenv("MYJCARD_MIGRATIONS_DATABASE_URL", "postgresql+asyncpg://o:p@h/db")
    for name in ("MYJCARD_PUBLIC_ORIGIN", "MYJCARD_MEDIA_ROOT", "MYJCARD_MEDIA_DELIVERY"):
        monkeypatch.delenv(name)

    assert load_job_settings(secrets_dir=local_environment / "absent").env == "prod"
    assert load_migration_settings(secrets_dir=local_environment / "absent").env == "prod"


def test_ac_wp008_job_settings_name_a_bad_variable_without_its_value(
    local_environment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MYJCARD_DATABASE_URL", "mysql://u:JobLeak1@h/db")

    with pytest.raises(SettingsError, match="MYJCARD_DATABASE_URL") as raised:
        load_job_settings(secrets_dir=local_environment / "absent")

    assert "JobLeak1" not in str(raised.value)
