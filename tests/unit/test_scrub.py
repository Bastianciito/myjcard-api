import json
import secrets
import time
from collections.abc import Callable

import pytest
from app.infra.observability.logging import MAX_SCRUB_CHARS, REDACTED, mask_secrets, scrub
from pydantic import BaseModel, ValidationError, field_validator

TIME_BUDGET_SECONDS = 0.25


def adversarial_inputs() -> dict[str, str]:
    return {
        "base64url_200kb": secrets.token_urlsafe(150_000),
        "password_dash_1000": "password-" * 1000,
        "a_dash_20000": "a-" * 20_000,
        "scheme_colons_50000": "://:" * 50_000,
        "scheme_at_50000": "://u:" + "@" * 200_000,
        "assignments_20000": "password=" * 20_000,
        "quotes_20000": 'a:"' * 20_000,
        "headers_20000": "Authorization: " * 20_000,
        "validation_inputs_20000": "input_value=" * 20_000,
        "unclosed_quotes_200": ("x: '" + "y" * 1000) * 200,
    }


@pytest.mark.parametrize("name", list(adversarial_inputs()))
@pytest.mark.parametrize("function", [mask_secrets, scrub], ids=["uncapped", "capped"])
def test_ac4_scrubbing_is_linear_on_adversarial_input(
    name: str, function: Callable[[str], str]
) -> None:
    text = adversarial_inputs()[name]

    started = time.perf_counter()
    function(text)
    elapsed = time.perf_counter() - started

    assert elapsed < TIME_BUDGET_SECONDS, f"{name} took {elapsed:.3f}s"


def test_ac4_long_values_are_truncated_before_scrubbing() -> None:
    text = "x " * MAX_SCRUB_CHARS + "postgresql://u:S3cretPw@h/db"

    scrubbed = scrub(text)

    assert len(scrubbed) < MAX_SCRUB_CHARS + 64
    assert scrubbed.endswith("[TRUNCATED]")
    assert "S3cretPw" not in scrubbed


def test_ac4_truncation_drops_the_partial_token_at_the_cut() -> None:
    text = "y" * (MAX_SCRUB_CHARS - 10) + " postgresql://u:S3cretPw" + "z" * 100

    scrubbed = scrub(text)

    assert "S3cretPw" not in scrubbed
    assert "postgresql" not in scrubbed


def test_ac4_short_values_are_not_truncated() -> None:
    assert scrub("plain text") == "plain text"


@pytest.mark.parametrize(
    ("text", "leak"),
    [
        ("password: ColonPw1", "ColonPw1"),
        ("{'password': 'DictPw1', 'user': 'me'}", "DictPw1"),
        ('{"access_token": "JsonTok1", "user": "me"}', "JsonTok1"),
        ("X-Api-Key: HeaderKey1", "HeaderKey1"),
        ("x-api-key=HeaderKey1", "HeaderKey1"),
        ("{'session_id': \"Sess'1\"}", "Sess"),
        ('"client_secret":"NoSpace1"', "NoSpace1"),
    ],
)
def test_ac4_colon_quoted_json_and_header_forms_are_masked(text: str, leak: str) -> None:
    scrubbed = scrub(text)

    assert leak not in scrubbed
    assert REDACTED in scrubbed


@pytest.mark.parametrize(
    "text",
    [
        "{'user': 'me', 'count': 3}",
        '{"user": "me"}',
        "status: ok",
        "time=12ms route=/api/v1/healthz",
    ],
)
def test_ac4_non_sensitive_assignments_are_kept(text: str) -> None:
    assert scrub(text) == text


def test_ac4_json_stays_valid_after_masking() -> None:
    text = json.dumps({"access_token": "JsonTok1", "nested": {"password": "Pw2"}, "n": 1})

    assert json.loads(scrub(text)) == {
        "access_token": REDACTED,
        "nested": {"password": REDACTED},
        "n": 1,
    }


@pytest.mark.parametrize(
    ("text", "kept", "leak"),
    [
        ("postgresql://u:p@ssW0rd@h/db", "postgresql://u:", "ssW0rd"),
        ("postgresql+asyncpg://myjcard_app:a@b@c@db:5432/myjcard", "@db:5432/myjcard", "a@b@c"),
        ("https://:only@h/x", "https://:", "only"),
    ],
)
def test_ac4_url_credentials_are_masked_up_to_the_last_at(text: str, kept: str, leak: str) -> None:
    scrubbed = scrub(text)

    assert kept in scrubbed
    assert leak not in scrubbed


class Login(BaseModel):
    password: str
    profile: str

    @field_validator("password")
    @classmethod
    def _long_enough(cls, value: str) -> str:
        if len(value) < 64:
            raise ValueError("too short")
        return value


def test_ac4_validation_error_text_never_reveals_input_values() -> None:
    with pytest.raises(ValidationError) as raised:
        Login.model_validate({"password": "ValidPw1", "profile": {"note": 7, "pin": "Pin99"}})

    text = str(raised.value)
    assert "ValidPw1" in text
    assert "Pin99" in text
    scrubbed = scrub(text)

    assert "ValidPw1" not in scrubbed
    assert "Pin99" not in scrubbed
    assert "input_value=" in scrubbed
    assert "password" in scrubbed
