import unicodedata
from collections.abc import Mapping
from hashlib import sha256
from uuid import UUID, uuid4

import pytest
from app.domain import templates as templates_module
from app.domain.markup import Token, parse_markup
from app.domain.note_rules import (
    CardPlan,
    checksum,
    clean_tags,
    plan_cards,
    read_fields,
    sort_text,
)
from app.domain.note_type_rules import TemplateSource
from app.domain.refusals import Refusal
from app.domain.starting_content import STARTING_NOTE_TYPES, NoteKind, StartingNoteType
from app.domain.templates import NoteCards

from tests.support.timing import assert_within_cpu_budget

BASIC, REVERSED, OPTIONAL, CLOZE, _ = STARTING_NOTE_TYPES


def templates_of(note_type: StartingNoteType) -> dict[UUID, TemplateSource]:
    return {uuid4(): TemplateSource(item.front, item.back) for item in note_type.templates}


def planned(note_type: StartingNoteType, values: Mapping[str, str]) -> list[tuple[int, int]]:
    templates = templates_of(note_type)
    order = list(templates)
    cards = plan_cards(note_type.kind, templates, values)
    return [(order.index(card.template_id), card.ord) for card in cards]


def refused(action: object, *arguments: object, **options: object) -> Refusal:
    assert callable(action)
    with pytest.raises(Refusal) as caught:
        action(*arguments, **options)
    return caught.value


@pytest.mark.parametrize(
    ("note_type", "values", "expected"),
    [
        (BASIC, ["a", "b"], [(0, 0)]),
        (REVERSED, ["a", "b"], [(0, 0), (1, 0)]),
        (REVERSED, ["a", ""], [(0, 0)]),
        (OPTIONAL, ["a", "b", ""], [(0, 0)]),
        (OPTIONAL, ["a", "b", "y"], [(0, 0), (1, 0)]),
        (CLOZE, ["{{c2::b}} {{c1::a}} {{c2::c}}", ""], [(0, 1), (0, 2)]),
    ],
)
def test_ac_wp107_a_note_gets_a_card_per_template_or_cloze_number(
    note_type: StartingNoteType, values: list[str], expected: list[tuple[int, int]]
) -> None:
    assert planned(note_type, dict(zip(note_type.fields, values, strict=True))) == expected


@pytest.mark.parametrize(
    ("note_type", "values"),
    [(BASIC, ["", "b"]), (CLOZE, ["no holes", "x"]), (BASIC, ["  \n ", "b"])],
)
def test_ac_wp107_a_note_without_any_card_is_refused(
    note_type: StartingNoteType, values: list[str]
) -> None:
    fields = dict(zip(note_type.fields, values, strict=True))

    refusal = refused(plan_cards, note_type.kind, templates_of(note_type), fields)

    assert refusal.code == "note_without_cards"


def holes(count: int) -> str:
    return " ".join(f"{{{{c{number}::x}}}}" for number in range(1, count + 1))


def test_ac_wp107_a_note_gives_at_most_100_cards_and_none_is_rendered_over_that(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert len(planned(CLOZE, {"Texto": holes(100), "Extra": ""})) == 100

    def render(*_: object) -> None:
        raise AssertionError("a card was rendered")

    monkeypatch.setattr(NoteCards, "render", render)
    refusal = refused(
        plan_cards, NoteKind.CLOZE, templates_of(CLOZE), {"Texto": holes(101), "Extra": ""}
    )

    assert refusal.code == "too_many_cards"


@pytest.mark.parametrize(
    ("back", "extra"), [("{{Extra}}", "&" * 20_000), ("{{Extra}}" * 6, "&" * 4_000)]
)
def test_ac_wp107_both_sides_are_rendered_so_a_note_too_large_fails(back: str, extra: str) -> None:
    templates = {uuid4(): TemplateSource("{{Front}}", back * 11)}

    refusal = refused(plan_cards, NoteKind.STANDARD, templates, {"Front": "a", "Extra": extra})

    assert refusal.code == "card_too_large"


def test_ac_wp107_a_hundred_cards_of_a_long_field_take_little_time() -> None:
    text = holes(100) + " *a* {漢|かん}" * 1_000

    def plan(value: str) -> str:
        planned(CLOZE, {"Texto": value, "Extra": value})
        return value

    assert_within_cpu_budget(plan, text)


NAMES = ("Front", "Back")


@pytest.mark.parametrize(
    ("sent", "expected"),
    [
        ({"Back": "b", "Front": "a"}, {"Front": "a", "Back": "b"}),
        ({"Front": "a\r\nb\rc", "Back": "  "}, {"Front": "a\nb\nc", "Back": "  "}),
        ({"Front": "e\u0301 <b>", "Back": "\\*"}, {"Front": "e\u0301 <b>", "Back": "\\*"}),
        (
            {"Front": "a\r\n" * 10_000, "Back": ""},
            {"Front": "a\n" * 10_000, "Back": ""},
        ),
    ],
)
def test_ac_wp107_fields_are_kept_as_written_with_unix_line_breaks(
    sent: dict[str, str], expected: dict[str, str]
) -> None:
    assert read_fields(NAMES, sent, complete=True) == expected


def test_ac_wp107_a_field_name_is_found_in_nfc() -> None:
    assert read_fields(("Canción",), {"Cancio\u0301n": "x"}, complete=True) == {"Canción": "x"}


@pytest.mark.parametrize(
    "sent",
    [
        {"Front": "a"},
        {"Front": "a", "Back": "b", "Extra": "c"},
        {"front": "a", "Back": "b"},
        {"Front": "a", "Back": "b", "x\udfff": "c"},
    ],
)
def test_ac_wp107_a_new_note_sends_the_fields_of_its_type_and_no_other(
    sent: dict[str, str],
) -> None:
    assert refused(read_fields, NAMES, sent, complete=True).code == "note_fields_mismatch"


def test_ac_wp107_a_change_sends_some_fields_and_no_unknown_one() -> None:
    assert read_fields(NAMES, {"Back": "b"}, complete=False) == {"Back": "b"}
    assert refused(read_fields, NAMES, {"Other": "x"}, complete=False).code == (
        "note_fields_mismatch"
    )


@pytest.mark.parametrize("value", ["Secret\x00", "Secret\udfff", "\ud800Secret"])
def test_ac_wp107_nul_and_lone_surrogates_are_refused_without_quoting(value: str) -> None:
    refusal = refused(read_fields, NAMES, {"Front": value, "Back": ""}, complete=True)

    assert refusal.code == "invalid_field_text"
    [issue] = refusal.issues
    assert issue.loc == ("body", "fields", "Front")
    assert "Secret" not in refusal.detail + issue.msg


def test_ac_wp107_a_field_has_at_most_20000_characters() -> None:
    assert read_fields(NAMES, {"Front": "x" * 20_000, "Back": ""}, complete=True)

    refusal = refused(read_fields, NAMES, {"Front": "x" * 20_001, "Back": ""}, complete=True)

    assert refusal.code == "field_too_long"


def test_ac_wp107_the_checksum_is_of_the_first_field_in_nfc_and_trimmed() -> None:
    assert checksum("  Cafe\u0301 \n") == sha256("Café".encode()).digest()
    assert checksum("**a**") != checksum("a")


def test_ac_wp107_the_checksum_of_many_marks_takes_little_time() -> None:
    def summed(value: str) -> str:
        checksum(value)
        return value

    assert_within_cpu_budget(summed, "a" + "\u0316\u0301" * 10_000, budget=1.0)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("**a** {漢字|かんじ}", "a 漢字"),
        ("{{c1::Tokio::ciudad}} y\n{{c2::Lima}}", "Tokio y Lima"),
        ("![un gato](media:0193f6d0-0000-7000-8000-000000000001)", "un gato"),
        ("Cafe\u0301", "Café"),
    ],
)
def test_ac_wp107_the_sort_field_is_the_plain_text_of_the_first_field(
    value: str, expected: str
) -> None:
    assert sort_text(value) == expected


def test_ac_wp107_tags_are_saved_in_nfc_and_lower_case_without_repeats() -> None:
    assert clean_tags(["N5", "n5", "Cafe\u0301", "CAFÉ", "a::b", "İ"]) == [
        "n5",
        "café",
        "a::b",
        "i\u0307",
    ]


def numbered(count: int) -> list[str]:
    return [f"t{number}" for number in range(count)]


def test_ac_wp107_a_note_has_at_most_50_tags_and_leech_does_not_count() -> None:
    assert len(clean_tags(numbered(50))) == 50
    assert len(clean_tags([*numbered(50), "Leech", "T1"])) == 51
    assert refused(clean_tags, numbered(51)).code == "too_many_tags"


@pytest.mark.parametrize(
    "tag",
    ["", "a b", "a\u00a0b", "a\tb", "a\u3000b", "a\x00", "a\x9f", "a\udfff", "x" * 101, "İ" * 51],
)
def test_ac_wp107_a_tag_has_1_to_100_characters_without_spaces_or_controls(tag: str) -> None:
    refusal = refused(clean_tags, ["ok", tag])

    assert refusal.code == "invalid_tag"
    [issue] = refusal.issues
    assert issue.loc == ("body", "tags", 1)


def test_ac_wp107_a_tag_of_100_characters_is_kept() -> None:
    assert clean_tags(["x" * 100]) == ["x" * 100]


def test_ac_wp107_a_plan_names_the_template_and_the_number() -> None:
    templates = templates_of(BASIC)

    assert plan_cards(NoteKind.STANDARD, templates, {"Anverso": "a", "Reverso": ""}) == [
        CardPlan(next(iter(templates)), 0)
    ]


def test_ac_wp107_a_template_error_names_its_code_and_position() -> None:
    templates = {uuid4(): TemplateSource("ab {{Nothing}}", "x")}

    refusal = refused(plan_cards, NoteKind.STANDARD, templates, {"Front": "a"})

    assert refusal.code == "template_unknown_field"
    [issue] = refusal.issues
    assert issue.msg == "error at character 3"


def test_ac_wp107_a_field_is_parsed_once_for_all_the_cards_of_a_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parsed: list[str] = []

    def counting(source: str, *, clozes: bool = False) -> list[Token]:
        parsed.append(source)
        return parse_markup(source, clozes=clozes)

    monkeypatch.setattr(templates_module, "parse_markup", counting)

    planned(CLOZE, {"Texto": "{{c1::a}} {{c2::b}} {{c3::c}}", "Extra": "extra"})

    assert parsed.count("{{c1::a}} {{c2::b}} {{c3::c}}") == 1
    assert parsed.count("extra") == 1


@pytest.mark.parametrize("raw", ["J\u030c", "T\u0308", "H\u0331", "\u0130\u0316", "\u212b"])
def test_ac_wp107_a_tag_is_nfc_and_lower_case_however_often_cleaned(raw: str) -> None:
    [tag] = clean_tags([raw])

    assert tag == unicodedata.normalize("NFC", tag)
    assert clean_tags([tag]) == [tag]
