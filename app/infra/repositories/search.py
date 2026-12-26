import operator
from collections.abc import Mapping
from uuid import UUID

from sqlalchemy import (
    ColumnExpressionArgument,
    Text,
    column,
    exists,
    false,
    func,
    not_,
    or_,
    select,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.sql.elements import ColumnElement

from app.domain.markup import ESCAPE
from app.domain.markup import UUID as MEDIA_ID
from app.domain.scheduling import CardState
from app.domain.search import (
    Comparison,
    Condition,
    HasMedia,
    InDeck,
    IsInState,
    LapsesAre,
    MediaKind,
    OfNoteType,
    StudyState,
    Tagged,
    Term,
    TextContains,
)
from app.infra.db.study_models import CardRow, DeckRow, NoteRow, NoteTypeRow
from app.infra.repositories.decks import Window, in_study, learning_due, review_due, subtree

SPACES = r"\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000"
LONE_BACKSLASH = r"\\(?![*{}\[!:\\-])"
DESCRIPTION = rf"(?:[^\[\]\n\\]|{ESCAPE}|{LONE_BACKSLASH})*"
READING_TEXT = rf"(?:[^{{}}|\n\\]|{ESCAPE}|{LONE_BACKSLASH})+"
FILLED = rf"(?=(?:(?!\n)[{SPACES}])*[^{SPACES}{{}}|])"
SOUGHT = {
    MediaKind.IMAGE: rf"!\[{DESCRIPTION}\]\(media:{MEDIA_ID}\)",
    MediaKind.AUDIO: rf"\[audio\]\(media:{MEDIA_ID}\)",
}
OTHER_MARKS = (
    ESCAPE,
    rf"\{{{FILLED}{READING_TEXT}\|{FILLED}{READING_TEXT}\}}",
    r"\{\{c[1-9][0-9]{0,2}::",
)


def _marks(kind: MediaKind) -> str:
    others = [pattern for other, pattern in SOUGHT.items() if other is not kind]
    return "|".join([f"({SOUGHT[kind]})", *others, *OTHER_MARKS])


COMPARISONS = {
    Comparison.MORE: operator.gt,
    Comparison.AT_LEAST: operator.ge,
    Comparison.LESS: operator.lt,
    Comparison.AT_MOST: operator.le,
    Comparison.EQUAL: operator.eq,
    Comparison.DIFFERENT: operator.ne,
}
LIKE_SPECIALS = str.maketrans({"\\": "\\\\", "%": "\\%", "_": "\\_"})


def _has_card(*conditions: ColumnExpressionArgument[bool]) -> ColumnElement[bool]:
    return exists().where(CardRow.note_id == NoteRow.id, *conditions)


def _in_state(state: StudyState, window: Window) -> ColumnElement[bool]:
    match state:
        case StudyState.NEW:
            return _has_card(CardRow.state == CardState.NEW.value)
        case StudyState.SUSPENDED:
            return _has_card(CardRow.suspended)
        case StudyState.DUE:
            return _has_card(*in_study(window), or_(learning_due(window), review_due(window)))


def _has_media(kind: MediaKind) -> ColumnElement[bool]:
    values = func.jsonb_each_text(NoteRow.fields).table_valued("key", "value")
    marks = (
        func.regexp_matches(values.c.value, _marks(kind), "g")
        .table_valued(column("found", ARRAY(Text)))
        .render_derived()
        .lateral()
    )
    return exists(
        select(values.c.key)
        .select_from(values)
        .join(marks, true())
        .where(
            values.c.value.contains("](media:", autoescape=True),
            marks.c.found[1].is_not(None),
        )
    )


def _matches(  # noqa: PLR0911
    term: Term, user_id: UUID, window: Window, deck_paths: Mapping[InDeck, str | None]
) -> ColumnElement[bool]:
    match term:
        case TextContains(text):
            return NoteRow.sort_field.ilike(f"%{text.translate(LIKE_SPECIALS)}%", escape="\\")
        case InDeck():
            path = deck_paths[term]
            if path is None:
                return false()
            return _has_card(CardRow.deck_id.in_(select(DeckRow.id).where(*subtree(user_id, path))))
        case Tagged(tag):
            return NoteRow.tags.contains([tag])
        case OfNoteType(name):
            named = select(NoteTypeRow.id).where(
                NoteTypeRow.user_id == user_id, NoteTypeRow.name == name
            )
            return NoteRow.note_type_id.in_(named)
        case IsInState(state):
            return _in_state(state, window)
        case HasMedia(kind):
            return _has_media(kind)
        case LapsesAre(comparison, count):
            return _has_card(COMPARISONS[comparison](CardRow.lapses, count))


def search_clause(
    condition: Condition,
    user_id: UUID,
    window: Window,
    deck_paths: Mapping[InDeck, str | None],
) -> ColumnElement[bool]:
    clause = _matches(condition.term, user_id, window, deck_paths)
    return not_(clause) if condition.negated else clause
