import json
import secrets
from collections.abc import Callable

import pytest
from app.infra.observability.redaction import (
    MAX_SCRUB_CHARS,
    TRUNCATED,
    mask_secrets,
    redact,
    scrub,
)
from app.infra.observability.sensitive_names import (
    REDACTED,
    SENSITIVE_NAME_PARTS,
    SENSITIVE_NAMES,
)
from pydantic import BaseModel, ValidationError, field_validator

from tests.support.scrub_inputs import with_space_before_the_cap
from tests.support.timing import assert_within_cpu_budget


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
        "spaces_after_a_name_200000": "password" + " " * 200_000,
        "spaces_between_names_20000": "password \t  " * 20_000,
    }


@pytest.mark.parametrize("name", list(adversarial_inputs()))
@pytest.mark.parametrize("function", [mask_secrets, scrub], ids=["uncapped", "capped"])
def test_ac4_scrubbing_is_linear_on_adversarial_input(
    name: str, function: Callable[[str], str]
) -> None:
    text = adversarial_inputs()[name]

    assert_within_cpu_budget(function, text)


@pytest.mark.parametrize("name", list(adversarial_inputs()))
def test_ac4_scrubbing_is_linear_on_adversarial_input_capped_at_whitespace(name: str) -> None:
    text = with_space_before_the_cap(adversarial_inputs()[name])

    scrubbed = assert_within_cpu_budget(scrub, text)

    assert scrubbed != TRUNCATED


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


@pytest.mark.parametrize(
    ("text", "leaks"),
    [
        ('password="line1 L2\nline3', ("line1", "L2")),
        ("password='open quote " + "w " * 800 + "tail1\nnext", ("open", "tail1")),
        ('{"password": "unclosed Pw1 Pw2', ("unclosed", "Pw1", "Pw2")),
        ('token="never closed\r\nTok2"', ("never",)),
    ],
    ids=["double", "single_long", "json", "crlf"],
)
def test_ac8_unclosed_quoted_value_is_masked_to_the_end_of_the_line(
    text: str, leaks: tuple[str, ...]
) -> None:
    scrubbed = scrub(text)

    for leak in leaks:
        assert leak not in scrubbed
    assert REDACTED in scrubbed


def test_ac8_unclosed_quoted_value_keeps_the_following_lines() -> None:
    assert scrub('password="line1 L2\nuser=me') == f'password="{REDACTED}\nuser=me'


def test_ac8_quoted_value_cut_by_truncation_is_masked_to_the_cut() -> None:
    text = "x" * (MAX_SCRUB_CHARS - 20) + ' password="aaa bbb ccc ddd"'

    scrubbed = scrub(text)

    for leak in ("aaa", "bbb", "ccc", "ddd"):
        assert leak not in scrubbed
    assert scrubbed.endswith(f'password="{REDACTED}[TRUNCATED]')


@pytest.mark.parametrize(
    ("text", "leak"),
    [
        ("password=(Paren1)", "Paren1"),
        ("password={Brace1}", "Brace1"),
        ("password=[Bracket1]", "Bracket1"),
        ("pwd=;Semi1", "Semi1"),
        ("token=&Amp1", "Amp1"),
        ("secret=,Comma1", "Comma1"),
        ("password=)Close1", "Close1"),
        ("password=\\Back1", "Back1"),
    ],
)
def test_ac8_bare_values_may_start_with_any_non_whitespace_character(text: str, leak: str) -> None:
    scrubbed = scrub(text)

    assert leak not in scrubbed
    assert REDACTED in scrubbed


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("postgresql+asyncpg://u:pa/ss1@h/db", f"postgresql+asyncpg://u:{REDACTED}@h/db"),
        ("postgresql://u:pa?ss1@h/db", f"postgresql://u:{REDACTED}@h/db"),
        ("postgresql://u:pa#ss1@h/db", f"postgresql://u:{REDACTED}@h/db"),
        ("postgresql://u:a/b?c#d@e@h:5432/db x", f"postgresql://u:{REDACTED}@h:5432/db x"),
        ("https://ghp_UserOnlyTok1@github.com/x", f"https://{REDACTED}@github.com/x"),
    ],
)
def test_ac8_url_passwords_with_slash_query_or_fragment_are_masked(
    text: str, expected: str
) -> None:
    assert scrub(text) == expected


def test_ac8_urls_without_userinfo_are_kept() -> None:
    text = "https://h.example:8443/a/b go to http://h/x?y=1"

    assert scrub(text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            '{\\"password\\": \\"EscJson1\\", \\"user\\": \\"me\\"}',
            f'{{\\"password\\": \\"{REDACTED}\\", \\"user\\": \\"me\\"}}',
        ),
        (
            '{\\"password\\": \\"Esc\\\\\\"Quote1\\", \\"user\\": \\"me\\"}',
            f'{{\\"password\\": \\"{REDACTED}\\", \\"user\\": \\"me\\"}}',
        ),
        (
            '{\\"credentials\\": [\\"a]b\\", \\"EscList1\\"], \\"user\\": \\"me\\"}',
            f'{{\\"credentials\\": \\"{REDACTED}\\", \\"user\\": \\"me\\"}}',
        ),
        (
            '{"credentials": ["ListPw1", ["Nested1"]], "user": "me"}',
            f'{{"credentials": "{REDACTED}", "user": "me"}}',
        ),
        (
            "{'credentials': ('u', 'Tuple)Pw1'), 'user': 'me'}",
            f"{{'credentials': '{REDACTED}', 'user': 'me'}}",
        ),
        (
            '{"session": {"id": "Obj1", "k": {"v": "Obj2"}}, "user": "me"}',
            f'{{"session": "{REDACTED}", "user": "me"}}',
        ),
    ],
    ids=["escaped_json", "escaped_inner_quote", "escaped_list", "list", "tuple", "object"],
)
def test_ac8_escaped_json_and_lists_under_a_sensitive_name_are_masked(
    text: str, expected: str
) -> None:
    assert scrub(text) == expected


def test_ac8_unclosed_list_under_a_sensitive_name_is_masked_to_the_end_of_the_line() -> None:
    assert scrub('credentials=["ListPw1", "ListPw2"\nuser=me') == f"credentials={REDACTED}\nuser=me"


def test_ac8_assignments_inside_a_non_sensitive_value_are_masked() -> None:
    scrubbed = scrub('{"detail": "retry with password=Inner1 later"}')

    assert "Inner1" not in scrubbed
    assert "later" in scrubbed


@pytest.mark.parametrize(
    ("text", "leak"),
    [
        ('privateKey="PkVal1"', "PkVal1"),
        ("accessToken=CamelTok1", "CamelTok1"),
        ("apiKey: CamelKey1", "CamelKey1"),
        ("clientSecret=CamelSec1", "CamelSec1"),
        ("pass_word=Split1", "Split1"),
        ("2fa_token=DigitTok1", "DigitTok1"),
        ("ñ_password=UniPw1", "UniPw1"),
    ],
)
def test_ac8_camel_case_digit_and_unicode_names_match(text: str, leak: str) -> None:
    scrubbed = scrub(text)

    assert leak not in scrubbed
    assert REDACTED in scrubbed


@pytest.mark.parametrize("key", ["privateKey", "accessToken", "apiKey", "Pass_Word"])
def test_ac8_camel_case_mapping_keys_are_removed(key: str) -> None:
    assert redact({key: "leak-me", "user": "me"}) == {"user": "me"}


def test_ac8_masked_non_string_json_values_keep_the_document_valid() -> None:
    text = json.dumps({"token": 1, "secret": None, "credentials": ["a", 2], "n": 3})

    assert json.loads(scrub(text)) == {
        "token": REDACTED,
        "secret": REDACTED,
        "credentials": REDACTED,
        "n": 3,
    }


def test_ac8_validation_input_is_masked_up_to_its_last_input_type() -> None:
    text = "  Value error [type=value_error, input_value='a, input_type=Tail1', input_type=str]"

    scrubbed = scrub(text)

    assert "Tail1" not in scrubbed
    assert scrubbed.endswith(f"input_value={REDACTED}, input_type=str]")


def adversarial_ac8_inputs() -> dict[str, str]:
    return {
        "escaped_quotes_20000": '\\"password\\": \\"' * 20_000,
        "backslashes_200000": "password=" + "\\" * 200_000,
        "open_brackets_100000": "password=" + "[" * 100_000,
        "nested_quotes_50000": "password=[" + '"\\"' * 50_000,
        "url_at_signs_50000": "://u:" + "a/@" * 50_000,
        "token_userinfo_50000": "://u@" * 50_000,
        "names_20000": "a=" * 20_000 + "password=" + '"' * 20_000,
        "validation_tails_20000": "input_value=, input_type=" * 20_000,
    }


@pytest.mark.parametrize("name", list(adversarial_ac8_inputs()))
@pytest.mark.parametrize("function", [mask_secrets, scrub], ids=["uncapped", "capped"])
def test_ac8_scrubbing_stays_linear_on_adversarial_input(
    name: str, function: Callable[[str], str]
) -> None:
    text = adversarial_ac8_inputs()[name]

    assert_within_cpu_budget(function, text)


@pytest.mark.parametrize("name", list(adversarial_ac8_inputs()))
def test_ac8_scrubbing_stays_linear_on_adversarial_input_capped_at_whitespace(name: str) -> None:
    text = with_space_before_the_cap(adversarial_ac8_inputs()[name])

    scrubbed = assert_within_cpu_budget(scrub, text)

    assert scrubbed != TRUNCATED


ITEM12_NAMES = [
    "pwd",
    "Pwd",
    "PWD",
    "user_pwd",
    "user-pwd",
    "accessKey",
    "access_key",
    "access-key",
    "ACCESS_KEY",
    "authKey",
    "auth_key",
    "auth-key",
    "AUTH_KEY",
    "xAuth",
    "x_auth",
    "x-auth",
    "X-AUTH",
]


@pytest.mark.parametrize("name", ITEM12_NAMES)
def test_ac12_pwd_access_key_auth_key_and_x_auth_values_are_masked(name: str) -> None:
    for text in (f"{name}=Item12Val", f"{name}: Item12Val", f'{{"{name}": "Item12Val"}}'):
        scrubbed = scrub(text)

        assert "Item12Val" not in scrubbed
        assert REDACTED in scrubbed


@pytest.mark.parametrize("name", ITEM12_NAMES)
def test_ac12_pwd_access_key_auth_key_and_x_auth_mapping_keys_are_removed(name: str) -> None:
    assert redact({name: "Item12Val", "user": "me"}) == {"user": "me"}


UNION_PART_NAMES = [
    "csrf",
    "csrfHeader",
    "csrf_header",
    "csrf-header",
    "CSRF_HEADER",
    "bearer",
    "bearerValue",
    "bearer_value",
    "bearer-value",
    "BEARER_VALUE",
    "jwt",
    "idJwt",
    "id_jwt",
    "id-jwt",
    "ID_JWT",
]
UNION_EXACT_NAMES = [
    "pat",
    "Pat",
    "PAT",
    "auth",
    "Auth",
    "AUTH",
    "sid",
    "Sid",
    "SID",
    "s_id",
    "S-ID",
]


@pytest.mark.parametrize("name", UNION_PART_NAMES + UNION_EXACT_NAMES)
def test_ac12_union_names_values_are_masked(name: str) -> None:
    for text in (f"{name}=UnionVal1", f"{name}: UnionVal1", f'{{"{name}": "UnionVal1"}}'):
        scrubbed = scrub(text)

        assert "UnionVal1" not in scrubbed
        assert REDACTED in scrubbed


@pytest.mark.parametrize("name", UNION_PART_NAMES + UNION_EXACT_NAMES)
def test_ac12_union_names_mapping_keys_are_removed(name: str) -> None:
    assert redact({name: "UnionVal1", "user": "me"}) == {"user": "me"}


@pytest.mark.parametrize(
    "name",
    [
        "path",
        "patch",
        "pattern",
        "author",
        "authors",
        "authority",
        "oauth_provider",
        "side",
        "sidebar",
        "size",
        "field",
        "fields_count",
        "note_field",
        "trace_id",
        "span_id",
        "request_id",
        "principal",
        "event",
        "status",
    ],
)
def test_ac12_ordinary_names_are_kept(name: str) -> None:
    assert redact({name: "kept-value"}) == {name: "kept-value"}
    assert scrub(f"{name}=kept-value") == f"{name}=kept-value"


def test_ac12_sensitive_name_set_matches_the_web_list() -> None:
    assert SENSITIVE_NAME_PARTS == (
        "authorization",
        "cookie",
        "password",
        "passwd",
        "pwd",
        "passphrase",
        "secret",
        "token",
        "apikey",
        "accesskey",
        "authkey",
        "xauth",
        "session",
        "credential",
        "privatekey",
        "csrf",
        "bearer",
        "jwt",
        "inputvalue",
    )
    assert sorted(SENSITIVE_NAMES) == ["auth", "fields", "notefields", "pat", "sid"]


@pytest.mark.parametrize(
    "text",
    [
        '{"msg": "{\\"credentials\\": [\\"EscCut1\\", \\"EscCut2", "n": 1}',
        '{"msg": "{\\"credentials\\": [EscCut1, EscCut2", "n": 1}',
    ],
    ids=["inside_a_string", "between_items"],
)
def test_ac8_escaped_list_cut_by_its_enclosing_string_is_masked_to_the_cut(text: str) -> None:
    scrubbed = scrub(text)

    assert "EscCut1" not in scrubbed
    assert "EscCut2" not in scrubbed
    assert json.loads(scrubbed)["n"] == 1


def test_ac8_empty_userinfo_is_kept() -> None:
    assert scrub("ssh://@host/repo") == "ssh://@host/repo"
