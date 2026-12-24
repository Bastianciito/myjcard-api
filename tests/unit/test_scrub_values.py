import json
import pprint
import random
from collections.abc import Callable

import pytest
from app.infra.observability.redaction import (
    MAX_SCRUB_CHARS,
    TRUNCATED,
    mask_secrets,
    redact,
    scrub,
)
from app.infra.observability.sensitive_names import REDACTED

from tests.support.scrub_inputs import with_space_before_the_cap
from tests.support.timing import assert_within_cpu_budget


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            json.dumps({"credentials": ["Multi1", "Multi2"], "n": 1}, indent=2) + "\nuser=me",
            f'{{\n  "credentials": "{REDACTED}",\n  "n": 1\n}}\nuser=me',
        ),
        (
            "note " + json.dumps({"fields": {"Front": "Multi1", "Back": ["Multi2"]}}, indent=1),
            f'note {{\n "fields": "{REDACTED}"\n}}',
        ),
        ('password="Multi1 a\r\nMulti2 b" user=me', f'password="{REDACTED}" user=me'),
        ("credentials=[it's,\nMulti1] user=me", f"credentials={REDACTED} user=me"),
        ("password=Optional(\n  'Multi1 a'\n) user=me", f"password={REDACTED} user=me"),
        (
            "{'token': 'Multi1 a'\n          'Multi2 b', 'n': 1}",
            f"{{'token': '{REDACTED}', 'n': 1}}",
        ),
    ],
    ids=["list", "object", "quoted", "apostrophe", "call", "adjacent_literals"],
)
def test_ac8_value_closed_on_a_later_line_is_masked_up_to_its_close(
    text: str, expected: str
) -> None:
    assert scrub(text) == expected


@pytest.mark.parametrize(
    "text",
    ['password="Open1 a\nuser=me', "credentials=[Open1, Open2\nuser=me", "token=(Open1 a\nuser=me"],
)
def test_ac8_value_never_closed_is_masked_to_the_end_of_its_line(text: str) -> None:
    scrubbed = scrub(text)

    assert "Open" not in scrubbed
    assert scrubbed.endswith("\nuser=me")


def test_ac8_value_whose_close_was_truncated_is_masked_to_the_cut() -> None:
    lines = "".join(f'    "Cut{index} text",\n' for index in range(5000))
    text = f'note {{\n  "fields": [\n{lines}  ]\n}}'
    assert len(text) > MAX_SCRUB_CHARS

    scrubbed = scrub(text)

    assert "Cut" not in scrubbed
    assert scrubbed.endswith("[TRUNCATED]")


@pytest.mark.parametrize(
    ("text", "leaks"),
    [
        ('password="line1\npwd="Later1 Later2"', ("line1", "Later1", "Later2")),
        ('password="a\n"credentials": ["Later1","Later2"]', ("Later1", "Later2")),
        ('password="a\\\\" credentials="Later1 Later2"', ("Later1", "Later2")),
        ("session: token: Later1", ("Later1",)),
        ("credentials=[user=\"]'Later1 fields: Later2", ("Later1", "Later2")),
    ],
    ids=["quote_opens_another", "quote_opens_a_name", "ambiguous_escape", "chained", "stray_quote"],
)
def test_ac8_a_misread_close_never_exposes_the_next_sensitive_value(
    text: str, leaks: tuple[str, ...]
) -> None:
    scrubbed = scrub(text)

    for leak in leaks:
        assert leak not in scrubbed


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("password=b'Tail1 Tail2' user=me", f"password=b'{REDACTED}' user=me"),
        ("password=u'Tail1 Tail2' user=me", f"password=u'{REDACTED}' user=me"),
        ('{"token": r"Tail1 Tail2", "n": 1}', f'{{"token": r"{REDACTED}", "n": 1}}'),
        ('password: Optional("Tail1 Tail2") user=me', f"password: {REDACTED} user=me"),
        ("password=ab,Tail1 user=me", f"password={REDACTED} user=me"),
        ("pwd=;;Tail1 user=me", f"pwd={REDACTED} user=me"),
        ("password=ab&Tail1 user=me", f"password={REDACTED} user=me"),
        ("password=ab'Tail1 user=me", f"password={REDACTED} user=me"),
        ("password=[a]Tail1 user=me", f"password={REDACTED} user=me"),
        ("password=[a],Tail1 user=me", f"password={REDACTED} user=me"),
        ('password="ab"Tail1 user=me', f'password="{REDACTED}" user=me'),
        ("token='a' 'Tail1\\\\' user=me", f"token='{REDACTED}' user=me"),
        ("token='a' \"open user=me", f"token='{REDACTED}' \"open user=me"),
        ("password='ab'\"Tail1\" user=me", f"password='{REDACTED}' user=me"),
        ("token=https://ghp_x@h/p?k=Tail1 user=me", f"token={REDACTED} user=me"),
        ("token=mjc_pat_abc,Tail1 user=me", f"token={REDACTED} user=me"),
        ("token: Bearer ab,Tail1 user=me", f"token: {REDACTED} user=me"),
        (
            "x=" + repr(json.dumps({"password": 'ab"cd Tail1', "user": "me"})),
            f'x=\'{{"password": "{REDACTED}", "user": "me"}}\'',
        ),
    ],
)
def test_ac8_no_tail_of_a_sensitive_value_survives(text: str, expected: str) -> None:
    assert scrub(text) == expected


def test_ac8_masking_an_already_masked_text_changes_nothing() -> None:
    text = f"token={REDACTED}, input_type=str password={REDACTED} user=me"

    assert scrub(text) == text


@pytest.mark.parametrize(
    "document",
    [
        {"password": "ends with backslash\\", "user": "me", "n": 3},
        {"detail": "password=Json1,Json2 later", "n": 3},
        {"detail": 'password="Json1 Json2', "n": 3},
        {"detail": repr(json.dumps({"password": 'a"b Json1'})), "n": 3},
        {"detail": "Authorization: Digest Json1, Json2", "n": 3},
        {"detail": 'DETAIL:  Key (x)=("Json1") exists', "n": 3},
        {"token": 1, "secret": None, "credentials": {"a": ["Json1"]}, "n": 3},
        [{"token": -1.5e3}, {"n": 3}, "password=Json1"],
    ],
)
@pytest.mark.parametrize("separators", [None, (",", ":")], ids=["spaced", "compact"])
def test_ac8_valid_json_stays_valid_and_keeps_its_other_values(
    document: object, separators: tuple[str, str] | None
) -> None:
    scrubbed = scrub(json.dumps(document, separators=separators))

    assert "Json" not in scrubbed
    parsed = json.loads(scrubbed)
    if isinstance(document, dict):
        assert parsed["n"] == 3
        assert parsed.keys() == document.keys()
    else:
        assert parsed[1] == {"n": 3}


def test_ac8_json_without_secrets_is_returned_unchanged() -> None:
    text = '{"a" : [1, 2.50, true, null, "\\u00f1 \\"x\\""],\n "b":{}}'

    assert scrub(text) == text


@pytest.mark.parametrize("text", ["[" * 5000, '{"a": ', '["password=Bad1'])
def test_ac8_text_that_only_looks_like_json_is_still_scrubbed(text: str) -> None:
    assert "Bad1" not in scrub(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ffmpeg --password=Dash1 -i x", f"ffmpeg --password={REDACTED} -i x"),
        ("run -token=Dash1 -i x", f"run -token={REDACTED} -i x"),
        ('{"--token": "Dash1"}', f'{{"--token": "{REDACTED}"}}'),
        ("{'--token': 'Dash1'}", f"{{'--token': '{REDACTED}'}}"),
    ],
)
def test_ac8_names_with_leading_dashes_are_masked(text: str, expected: str) -> None:
    assert scrub(text) == expected


def test_ac8_brackets_too_tangled_to_match_are_masked_to_the_end_of_the_text() -> None:
    scrubbed = mask_secrets("'\\'pat=x(\\'\"\\\\\"" * 2000 + "\nTangled1")

    assert "Tangled1" not in scrubbed


SPLIT_NAMES = ["access.key", "x auth", "x.auth", "private key", "s.i.d", "--token", "pass/word"]


@pytest.mark.parametrize("name", SPLIT_NAMES)
def test_ac12_names_are_compared_by_letters_and_digits_only(name: str) -> None:
    assert redact({name: "Split1", "user": "me"}) == {"user": "me"}
    assert "Split1" not in scrub(f'x {{"{name}": "Split1"}}')
    assert "Split1" not in scrub(json.dumps({name: "Split1"}))


@pytest.mark.parametrize(
    "text",
    [
        "access.key=Split1",
        "x auth: Split1",
        "invalid api key: Split1",
        "card.fields=Split1",
        "line\\nauth=Split1",
    ],
)
def test_ac12_split_names_match_in_free_text(text: str) -> None:
    assert "Split1" not in scrub(text)


@pytest.mark.parametrize("name", ["paté", "pañt", "authé", "ñsid"])
def test_ac12_letters_outside_ascii_count_as_in_web(name: str) -> None:
    assert redact({name: "kept"}) == {name: "kept"}
    assert scrub(f"{name}=kept") == f"{name}=kept"


def test_ac12_a_value_is_not_read_as_the_first_word_of_a_name() -> None:
    assert scrub("grant=token user=me") == "grant=token user=me"


SPECIAL_CHARS = "\"'\\ ,;}]{[()\n\tñ:=&@/"
FUZZ_NAMES = ("password", "--token", "x auth", "access.key", "credentials", "fields")
SERIALIZERS: tuple[Callable[[object], str], ...] = (
    json.dumps,
    repr,
    lambda value: json.dumps(value, indent=2),
    lambda value: json.dumps(value, separators=(",", ":")),
    lambda value: pprint.pformat(value, width=20),
)
WRAPPERS: tuple[Callable[[str], str], ...] = (
    json.dumps,
    repr,
    lambda text: repr(text.encode()),
    lambda text: f"log {text}",
    lambda text: json.dumps({"m": text, "n": 1}),
    lambda text: repr({"m": text, "n": 1}),
)


def test_ac8_no_serialised_secret_survives_any_nesting_of_json_and_repr() -> None:
    choose = random.Random(20261222)  # noqa: S311
    for _ in range(4000):
        noise = ["".join(choose.choices(SPECIAL_CHARS, k=choose.randrange(6))) for _ in range(3)]
        secret = f"{noise[0]}Fuzz1{noise[1]}Fuzz2{noise[2]}"
        value = choose.choice([secret, [secret, "b"], {"k": ["z", {"j": secret}]}, ("t", secret)])
        document = {"user": "me", choose.choice(FUZZ_NAMES): value, "n": 3}
        text = choose.choice(SERIALIZERS)(document)
        for _ in range(choose.randrange(4)):
            text = choose.choice(WRAPPERS)(text)

        assert "Fuzz" not in scrub(text), text


def adversarial_values() -> dict[str, str]:
    units = {
        "bare_with_commas": "password=a,",
        "bare_with_quotes": 'password=a"b",',
        "quotes_closed_on_later_lines": 'pwd="a\n',
        "open_lists_on_many_lines": "password=[\n",
        "open_lists_with_strings": "credentials=['\"\n",
        "open_calls": "password=Optional(",
        "ambiguous_escapes": "password=['\\\\\" ",
        "adjacent_literals": 'password="a"\n"b"',
        "markers": "token=[REDACTED]",
        "schemes": "token: Bearer ",
        "repeated_schemes": "basic ",
        "strings_of_mixed_escapes": "'\\'pat=x(\\'\"\\\\\"",
        "dashes": "--",
        "words": "a b ",
        "dots": "a.",
    }
    return {name: f"token: {unit * 100_000}"[:200_000] for name, unit in units.items()} | {
        "deep_json": "[" * 900 + '"password=a"' + "]" * 900,
        "wide_json": json.dumps(["password=a"] * 15_000),
    }


@pytest.mark.parametrize("name", list(adversarial_values()))
@pytest.mark.parametrize("function", [mask_secrets, scrub], ids=["uncapped", "capped"])
def test_ac8_value_scanning_stays_linear_on_adversarial_input(
    name: str, function: Callable[[str], str]
) -> None:
    text = adversarial_values()[name]

    assert_within_cpu_budget(function, text)


@pytest.mark.parametrize("name", list(adversarial_values()))
def test_ac8_value_scanning_stays_linear_on_adversarial_input_capped_at_whitespace(
    name: str,
) -> None:
    text = with_space_before_the_cap(adversarial_values()[name])

    scrubbed = assert_within_cpu_budget(scrub, text)

    assert scrubbed != TRUNCATED


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("password=password='(\nMemoPw1'", f"password={REDACTED}"),
        ('password=password="(\nMemoPw1 more"', f"password={REDACTED}"),
        ("password=password='(\nMemoPw1' user=me", f"password={REDACTED} user=me"),
    ],
    ids=["r1_security_api_1", "r1_code_api_1", "text_after_the_value"],
)
def test_ac_wp008_a_closing_quote_is_found_after_a_later_scan_did_not_find_one(
    text: str, expected: str
) -> None:
    assert scrub(text) == expected


@pytest.mark.parametrize("name", ["pwd=", "pwd=pwd="])
@pytest.mark.parametrize("quotes", ['"""', "'''", '\\"\\"\\"'])
def test_ac_wp008_a_triple_quoted_value_is_masked_whole(name: str, quotes: str) -> None:
    complete = scrub(f"{name}{quotes}x= TriplePw1\nTriplePw2{quotes} user=me")
    cut = mask_secrets(f"{name}{quotes}x= TriplePw1\nTriplePw2", truncated=True)

    assert "TriplePw" not in complete
    assert complete.endswith(" user=me")
    assert "TriplePw" not in cut


ADJACENT_LITERALS_CPU_BUDGET_SECONDS = 2.0


def test_ac_wp008_a_missing_memo_goes_over_the_budget_on_adjacent_literals() -> None:
    text = "\\n\\\\'password=password='" * 10_000

    assert_within_cpu_budget(mask_secrets, text, budget=ADJACENT_LITERALS_CPU_BUDGET_SECONDS)
