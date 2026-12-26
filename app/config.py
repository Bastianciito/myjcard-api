import re
from ipaddress import ip_address
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["local", "ci", "prod"]
MediaDelivery = Literal["x-accel", "direct"]
LogLevel = Literal["debug", "info", "warning", "error"]

ENV_PREFIX = "MYJCARD_"
TRUSTED_PROXY = "FORWARDED_ALLOW_IPS"
SECRETS_DIR = Path("/run/secrets")
ENV_FILE = Path(".env")
BROWSER_ORIGIN = re.compile(r"https://([a-z0-9._-]+|\[[0-9a-f:.]+\])(:[1-9][0-9]{0,4})?")
DEFAULT_HTTPS_PORT = ":443"
ASYNCPG_SCHEME = "postgresql+asyncpg://"


class SettingsError(RuntimeError):
    pass


def _require_asyncpg_url(value: SecretStr) -> SecretStr:
    if not value.get_secret_value().startswith(ASYNCPG_SCHEME):
        raise ValueError("must be a postgresql+asyncpg:// URL")
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_file=ENV_FILE,
        extra="ignore",
        frozen=True,
    )

    env: Environment
    database_url: SecretStr
    public_origin: str
    media_root: Path
    media_delivery: MediaDelivery = "x-accel"
    log_level: LogLevel = "info"
    otel_sdk_disabled: bool = Field(default=False, validation_alias="OTEL_SDK_DISABLED")

    @field_validator("database_url")
    @classmethod
    def _database_url_uses_asyncpg(cls, value: SecretStr) -> SecretStr:
        return _require_asyncpg_url(value)

    @field_validator("public_origin")
    @classmethod
    def _public_origin_is_bare_https_origin(cls, value: str) -> str:
        parts = urlsplit(value)
        bare = not (parts.path or parts.query or parts.fragment or "@" in parts.netloc)
        if parts.scheme != "https" or not parts.hostname or not bare:
            raise ValueError("must be an https origin without credentials or path")
        if not BROWSER_ORIGIN.fullmatch(value) or value.endswith(DEFAULT_HTTPS_PORT):
            raise ValueError("must be written as browsers send it: lower case, without port 443")
        return value

    @model_validator(mode="after")
    def _direct_media_delivery_only_in_local(self) -> Self:
        if self.media_delivery == "direct" and self.env != "local":
            raise ValueError("MYJCARD_MEDIA_DELIVERY=direct is only allowed when MYJCARD_ENV=local")
        return self


class JobSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_file=ENV_FILE,
        extra="ignore",
        frozen=True,
    )

    env: Environment
    database_url: SecretStr
    log_level: LogLevel = "info"
    seed_password: SecretStr | None = None

    @field_validator("database_url")
    @classmethod
    def _database_url_uses_asyncpg(cls, value: SecretStr) -> SecretStr:
        return _require_asyncpg_url(value)


class MigrationSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_file=ENV_FILE,
        extra="ignore",
        frozen=True,
    )

    env: Environment
    migrations_database_url: SecretStr
    log_level: LogLevel = "info"

    @field_validator("migrations_database_url")
    @classmethod
    def _migrations_url_uses_asyncpg(cls, value: SecretStr) -> SecretStr:
        return _require_asyncpg_url(value)


def _variable_name(location: tuple[int | str, ...]) -> str:
    if not location:
        return "settings"
    field = str(location[0])
    if field == "otel_sdk_disabled":
        return "OTEL_SDK_DISABLED"
    if field.isupper():
        return field
    return f"{ENV_PREFIX}{field.upper()}"


def _describe(error: ValidationError) -> str:
    problems = []
    for detail in error.errors(include_input=False, include_url=False):
        reason = "missing" if detail["type"] == "missing" else detail["msg"]
        problems.append(f"{_variable_name(detail['loc'])} ({reason})")
    return "invalid settings: " + "; ".join(problems)


def check_trusted_proxy(env: Environment, value: str | None) -> None:
    if env != "prod":
        return
    try:
        is_one_address = not ip_address(value or "").is_unspecified
    except ValueError:
        is_one_address = False
    if not is_one_address:
        raise SettingsError(f"invalid settings: {TRUSTED_PROXY} (must be exactly one IP address)")


def _existing(secrets_dir: Path) -> Path | None:
    return secrets_dir if secrets_dir.is_dir() else None


def load_settings(secrets_dir: Path = SECRETS_DIR) -> Settings:
    try:
        return Settings(_secrets_dir=_existing(secrets_dir))
    except ValidationError as error:
        raise SettingsError(_describe(error)) from None


def load_job_settings(secrets_dir: Path = SECRETS_DIR) -> JobSettings:
    try:
        return JobSettings(_secrets_dir=_existing(secrets_dir))
    except ValidationError as error:
        raise SettingsError(_describe(error)) from None


def load_migration_settings(secrets_dir: Path = SECRETS_DIR) -> MigrationSettings:
    try:
        return MigrationSettings(_secrets_dir=_existing(secrets_dir))
    except ValidationError as error:
        raise SettingsError(_describe(error)) from None
