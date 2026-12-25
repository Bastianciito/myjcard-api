from uuid import UUID

import pytest
from app.domain.note_type_rules import (
    NoteSample,
    TemplateSource,
    check_definition,
    check_existing_cards,
)
from app.domain.refusals import Refusal
from app.domain.starting_content import STARTING_NOTE_TYPES, NoteKind

CARD = UUID(int=1)
FIELDS = ("Front", "Back")


def refusal(
    front: str,
    back: str = "{{Back}}",
    kind: NoteKind = NoteKind.STANDARD,
    fields: tuple[str, ...] = FIELDS,
    extra: int = 0,
) -> tuple[str, tuple[str | int, ...]]:
    templates = [TemplateSource(front, back)] * (1 + extra)
    with pytest.raises(Refusal) as refused:
        check_definition(kind, fields, templates)
    issues = refused.value.issues
    return refused.value.code, issues[0].loc if issues else ()


def test_ac_wp106_the_starting_note_types_pass_the_checks() -> None:
    for note_type in STARTING_NOTE_TYPES:
        check_definition(
            note_type.kind,
            note_type.fields,
            [TemplateSource(item.front, item.back) for item in note_type.templates],
        )


@pytest.mark.parametrize(
    "name", ["{a", "a}", "a:b", "#a", "^a", "/a", "!a", "&a", ">a", "=a", "FrontSide"]
)
def test_ac_wp106_a_field_name_that_no_tag_can_hold_is_refused(name: str) -> None:
    assert refusal("x", fields=("Back", name)) == (
        "invalid_field_name",
        ("body", "fields", 1, "name"),
    )


def test_ac_wp106_two_fields_cannot_share_a_name_without_looking_at_case() -> None:
    assert refusal("x", fields=("Back", "back"))[0] == "duplicate_field_name"


@pytest.mark.parametrize(
    ("front", "back", "code", "side"),
    [
        ("{{Front", "x", "template_unclosed_tag", "front"),
        ("x", "{{Back", "template_unclosed_tag", "back"),
        ("{{}}", "x", "template_invalid_tag", "front"),
        ("{{#Front}}", "x", "template_unbalanced_section", "front"),
        ("{{FrontSide}}", "x", "template_front_side_on_front", "front"),
        ("{{Other}}", "x", "template_unknown_field", "front"),
        ("x", "{{Other}}", "template_unknown_field", "back"),
        ("x", "{{#Front}}{{Other}}{{/Front}}", "template_unknown_field", "back"),
        ("{{front}}", "x", "template_unknown_field", "front"),
    ],
)
def test_ac_wp106_a_template_must_parse_and_render_with_blank_fields(
    front: str, back: str, code: str, side: str
) -> None:
    assert refusal(front, back) == (code, ("body", "templates", 0, side))


def test_ac_wp106_a_template_that_grows_over_the_size_of_a_card_is_refused() -> None:
    assert refusal("&" * 10_000, "{{FrontSide}}" * 100)[0] == "card_too_large"


def test_ac_wp106_cloze_has_one_template_with_a_cloze_on_the_front() -> None:
    cloze = NoteKind.CLOZE

    check_definition(cloze, FIELDS, [TemplateSource("{{cloze:Front}}", "{{Back}}")])
    assert refusal("{{cloze:Front}}", kind=cloze, extra=1)[0] == "cloze_one_template"
    assert refusal("{{Front}}", "{{cloze:Front}}", cloze) == (
        "cloze_missing",
        ("body", "templates", 0, "front"),
    )
    assert refusal("\\{{cloze:Front}}", kind=cloze)[0] == "cloze_missing"


@pytest.mark.parametrize(("front", "back"), [("{{cloze:Front}}", "x"), ("x", "{{cloze:Back}}")])
def test_ac_wp106_only_cloze_types_use_a_cloze(front: str, back: str) -> None:
    assert refusal(front, back)[0] == "cloze_not_allowed"


def existing(
    kind: NoteKind, front: str, values: dict[str, str], ords: tuple[int, ...], back: str = "b"
) -> str | None:
    try:
        check_existing_cards(
            kind, {CARD: TemplateSource(front, back)}, [NoteSample(values, {CARD: ords})]
        )
    except Refusal as refused:
        return refused.code
    return None


def test_ac_wp106_a_change_that_empties_an_existing_card_is_refused() -> None:
    values = {"Front": "cat", "Back": ""}

    assert existing(NoteKind.STANDARD, "{{Front}}", values, (0,)) is None
    assert existing(NoteKind.STANDARD, "{{Back}}", values, (0,)) == "template_empties_card"
    assert existing(NoteKind.STANDARD, "{{Back}}", values, ()) is None


def test_ac_wp106_a_change_that_loses_the_cloze_of_a_card_is_refused() -> None:
    values = {"Front": "{{c1::a}} {{c2::b}}", "Back": "{{c1::c}}"}
    cloze = NoteKind.CLOZE

    assert existing(cloze, "{{cloze:Front}}", values, (1, 2)) is None
    assert existing(cloze, "Say: {{cloze:Back}}", values, (1, 2)) == "template_empties_card"


def test_ac_wp106_a_change_that_takes_a_note_over_the_limits_is_refused() -> None:
    many = "".join(f"{{{{c{number}::x}}}}" for number in range(1, 102))
    values = {"Front": "{{c1::a}}", "Back": many}
    cloze = NoteKind.CLOZE

    assert existing(cloze, "{{cloze:Back}}", values, (1,)) == "too_many_cards"
    large = {"Front": "&" * 10_000, "Back": ""}
    assert (
        existing(NoteKind.STANDARD, "{{Front}}", large, (0,), "{{FrontSide}}" * 100)
        == "card_too_large"
    )
