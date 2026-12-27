from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from app.domain.card_limits import CardLimitError
from app.domain.refusals import FieldIssue, Refusal, invalid
from app.domain.starting_content import NoteKind
from app.domain.templates import (
    CardTemplate,
    NoteCards,
    NoteFields,
    Operation,
    Tag,
    TemplateError,
    TemplateParts,
    is_valid_field_name,
)

MAX_NOTE_TYPES = 100
MAX_TYPE_FIELDS = 50
MAX_TYPE_TEMPLATES = 20
MAX_NOTE_CARDS = 100
TRIAL_CLOZE = 1


@dataclass(frozen=True, slots=True)
class TemplateSource:
    front: str
    back: str


@dataclass(frozen=True, slots=True)
class NoteSample:
    values: Mapping[str, str]
    cards: Mapping[UUID, Sequence[int]]


def check_field_names(names: Sequence[str]) -> None:
    seen: set[str] = set()
    for position, name in enumerate(names):
        loc = ("body", "fields", position, "name")
        if not is_valid_field_name(name):
            issue = FieldIssue(loc, "a tag cannot hold this name", "invalid_field_name")
            raise invalid("invalid_field_name", "A field name cannot be used.", [issue])
        if name.lower() in seen:
            issue = FieldIssue(loc, "the name is repeated", "duplicate_field_name")
            raise invalid("duplicate_field_name", "Two fields have the same name.", [issue])
        seen.add(name.lower())


def _uses_cloze(parts: TemplateParts) -> bool:
    return any(isinstance(part, Tag) and part.operation is Operation.CLOZE for part in parts)


def _refused_side(error: TemplateError | CardLimitError, loc: tuple[str | int, ...]) -> Refusal:
    if isinstance(error, TemplateError):
        issue = FieldIssue(loc, f"error at character {error.position}", error.code.value)
    else:
        issue = FieldIssue(loc, "the card side is too large", error.code.value)
    return invalid(issue.type, "A template is not valid.", [issue])


def _check_template(
    kind: NoteKind, position: int, source: TemplateSource, blank: NoteFields
) -> None:
    sides = (
        ("front", CardTemplate.parse, (source.front, "")),
        ("back", CardTemplate.parse, ("", source.back)),
    )
    for side, parse, texts in sides:
        loc = ("body", "templates", position, side)
        try:
            parsed = parse(*texts)
            NoteCards(parsed, blank)
        except (TemplateError, CardLimitError) as error:
            raise _refused_side(error, loc) from None
        parts = parsed.front if side == "front" else parsed.back
        if kind is NoteKind.STANDARD and _uses_cloze(parts):
            issue = FieldIssue(loc, "only Cloze types use cloze", "cloze_not_allowed")
            raise invalid("cloze_not_allowed", "Only a Cloze type uses {{cloze:…}}.", [issue])
        if kind is NoteKind.CLOZE and side == "front" and not _uses_cloze(parts):
            issue = FieldIssue(loc, "the front needs {{cloze:Field}}", "cloze_missing")
            raise invalid("cloze_missing", "The front of a Cloze type needs a cloze.", [issue])
    try:
        cards = NoteCards(CardTemplate.parse(source.front, source.back), blank)
        cards.render(TRIAL_CLOZE if kind is NoteKind.CLOZE else None)
    except CardLimitError as error:
        raise _refused_side(error, ("body", "templates", position, "back")) from None


def check_definition(
    kind: NoteKind, field_names: Sequence[str], templates: Sequence[TemplateSource]
) -> None:
    check_field_names(field_names)
    if kind is NoteKind.CLOZE and len(templates) != 1:
        raise invalid("cloze_one_template", "A Cloze type has exactly one template.")
    blank = NoteFields(dict.fromkeys(field_names, ""))
    for position, source in enumerate(templates):
        _check_template(kind, position, source, blank)


def too_many_cards() -> Refusal:
    return invalid("too_many_cards", f"A note gives at most {MAX_NOTE_CARDS} cards.")


def _emptied() -> Refusal:
    return invalid(
        "template_empties_card", "The change would leave an existing card with an empty front."
    )


def _check_note(
    kind: NoteKind,
    templates: Mapping[UUID, CardTemplate],
    note: NoteSample,
    before_each_card: Callable[[], None],
) -> None:
    fields = NoteFields(note.values)
    for template_id, template in templates.items():
        cards = NoteCards(template, fields)
        numbers: tuple[int, ...] = ()
        if kind is NoteKind.CLOZE:
            numbers = cards.cloze_numbers()
            if len(numbers) > MAX_NOTE_CARDS:
                raise too_many_cards()
        for number in note.cards.get(template_id, ()):
            before_each_card()
            if kind is NoteKind.CLOZE and number not in numbers:
                raise _emptied()
            if not cards.render(number if kind is NoteKind.CLOZE else None).exists:
                raise _emptied()


def check_existing_cards(
    kind: NoteKind,
    templates: Mapping[UUID, TemplateSource],
    notes: Iterable[NoteSample],
    before_each_card: Callable[[], None] = lambda: None,
) -> None:
    parsed = {
        template_id: CardTemplate.parse(source.front, source.back)
        for template_id, source in templates.items()
    }
    try:
        for note in notes:
            _check_note(kind, parsed, note, before_each_card)
    except CardLimitError as error:
        raise invalid(error.code.value, "The change takes a card over its size limit.") from None
