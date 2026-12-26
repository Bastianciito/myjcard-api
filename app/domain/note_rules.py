from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID

from app.domain.card_limits import CardLimitCode, CardLimitError
from app.domain.card_text import plain_text, text_for_checksum
from app.domain.markup import UNSTORABLE, parse_markup
from app.domain.note_tags import clean_tag
from app.domain.note_type_rules import MAX_NOTE_CARDS, TemplateSource, too_many_cards
from app.domain.refusals import FieldIssue, Refusal, invalid
from app.domain.starting_content import NoteKind
from app.domain.templates import CardTemplate, NoteCards, NoteFields, TemplateError
from app.domain.text_rules import to_nfc

MAX_NOTE_TAGS = 50
SYSTEM_TAGS = frozenset({"leech"})
MAX_FIELD_CHARS = 20_000


@dataclass(frozen=True, slots=True)
class CardPlan:
    template_id: UUID
    ord: int


def _mismatch() -> Refusal:
    return invalid("note_fields_mismatch", "The fields sent are not the ones of the note type.")


def _refused_field(name: str, code: str, message: str) -> Refusal:
    issue = FieldIssue(("body", "fields", name), message, code)
    return invalid(code, "A field is not valid.", [issue])


def _field_value(name: str, raw: str) -> str:
    if UNSTORABLE.search(raw):
        raise _refused_field(name, "invalid_field_text", "NUL or lone surrogates")
    value = raw.replace("\r\n", "\n").replace("\r", "\n")
    if len(value) > MAX_FIELD_CHARS:
        raise _refused_field(name, "field_too_long", f"over {MAX_FIELD_CHARS} characters")
    return value


def read_fields(names: Sequence[str], sent: Mapping[str, str], *, complete: bool) -> dict[str, str]:
    given: dict[str, str] = {}
    longest = max(map(len, names)) * 4
    for key, value in sent.items():
        if len(key) > longest or UNSTORABLE.search(key):
            raise _mismatch()
        name = to_nfc(key)
        if name not in names or name in given:
            raise _mismatch()
        given[name] = value
    if complete and len(given) != len(names):
        raise _mismatch()
    return {name: _field_value(name, given[name]) for name in names if name in given}


def checksum(first_field: str) -> bytes:
    return sha256(text_for_checksum(first_field).encode()).digest()


def sort_text(first_field: str) -> str:
    return to_nfc(plain_text(parse_markup(first_field, clozes=True)))


def _tag_refusal(position: int, reason: ValueError) -> Refusal:
    issue = FieldIssue(("body", "tags", position), str(reason), "invalid_tag")
    return invalid("invalid_tag", "A tag is not valid.", [issue])


def clean_tags(sent: Sequence[str]) -> list[str]:
    tags: dict[str, None] = {}
    for position, raw in enumerate(sent):
        try:
            tags[clean_tag(raw)] = None
        except ValueError as error:
            raise _tag_refusal(position, error) from None
    if len(tags.keys() - SYSTEM_TAGS) > MAX_NOTE_TAGS:
        raise invalid("too_many_tags", f"A note has at most {MAX_NOTE_TAGS} tags.")
    return list(tags)


def _refused_template(error: TemplateError) -> Refusal:
    issue = FieldIssue(("body",), f"error at character {error.position}", error.code.value)
    return invalid(error.code.value, "A template of the note type is not valid.", [issue])


def _numbers(kind: NoteKind, cards: NoteCards) -> tuple[int, ...]:
    return cards.cloze_numbers() if kind is NoteKind.CLOZE else (0,)


def plan_cards(
    kind: NoteKind, templates: Mapping[UUID, TemplateSource], values: Mapping[str, str]
) -> list[CardPlan]:
    try:
        fields = NoteFields(values)
        sides = {
            template_id: NoteCards(CardTemplate.parse(source.front, source.back), fields)
            for template_id, source in templates.items()
        }
        wanted = [(template_id, _numbers(kind, cards)) for template_id, cards in sides.items()]
        if sum(len(numbers) for _, numbers in wanted) > MAX_NOTE_CARDS:
            raise too_many_cards()
        plan = [
            CardPlan(template_id, number)
            for template_id, numbers in wanted
            for number in numbers
            if sides[template_id].render(number or None).exists
        ]
    except TemplateError as error:
        raise _refused_template(error) from None
    except CardLimitError as error:
        if error.code is CardLimitCode.FIELD_TOO_LONG and error.field is not None:
            raise _refused_field(error.field, error.code.value, "the field is too long") from None
        raise invalid(error.code.value, "A card of this note is too large.") from None
    if not plan:
        raise invalid("note_without_cards", "No card of this note would have a front.")
    return plan
