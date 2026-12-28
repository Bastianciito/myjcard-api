import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from itertools import batched
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.card_html import CardAudio
from app.domain.queue import (
    LogicalDay,
    NewCard,
    NewReviewMix,
    StudiedCard,
    build_queue,
)
from app.domain.refusals import Refusal, conflict
from app.domain.scheduling import (
    CardSchedState,
    CardState,
    FsrsScheduler,
    PresetConfig,
    Rating,
    ReviewOutcome,
    Scheduler,
)
from app.domain.study import (
    LEECH_TAG,
    BuryRules,
    fits_the_batch,
    is_buried_with_its_sibling,
    warns_of_leech,
)
from app.domain.templates import CardTemplate, NoteCards, NoteFields
from app.infra.db.study_models import CardRow, NoteRow, NoteTypeRow, ReviewLogRow
from app.infra.repositories.decks import Decks
from app.infra.repositories.locks import lock_owner
from app.infra.repositories.note_types import NoteTypes
from app.infra.repositories.study import Candidate, DeckSettings, Study
from app.services.cards import card_not_found
from app.services.clock import Clock
from app.services.decks import (
    DeckCounts,
    StudyClock,
    Today,
    counts_of,
    deck_not_found,
    today_of,
)
from app.services.refusing import refusing

RENDERED_AT_ONCE = 5
SUSPEND = "suspend"
RESTORED = (
    "state",
    "step",
    "stability",
    "difficulty",
    "ease_factor",
    "interval_days",
    "reps",
    "lapses",
)
ONE_DATE = timedelta(days=1)

logger = structlog.get_logger()

SCHEDULER: Scheduler = FsrsScheduler()


def _card_changed() -> Refusal:
    return conflict("card_changed", "The card changed since it was read: read the cards again.")


def _review_id_reused() -> Refusal:
    return conflict("client_review_id_reused", "This client_review_id belongs to another answer.")


def _nothing_to_undo() -> Refusal:
    return conflict("nothing_to_undo", "No answer of today can be undone.")


@dataclass(frozen=True, slots=True)
class Intervals:
    again: int
    hard: int
    good: int
    easy: int


@dataclass(frozen=True, slots=True, kw_only=True)
class StudyCard:
    card_id: UUID
    note_id: UUID
    deck_id: UUID
    version: int
    state: str
    due: datetime | None
    buried: bool
    front: str
    back: str
    css: str
    audio_front: Sequence[CardAudio]
    audio_back: Sequence[CardAudio]
    autoplay_audio: bool
    intervals: Intervals


@dataclass(frozen=True, slots=True)
class StudyBatch:
    cards: Sequence[StudyCard]
    counts: DeckCounts


@dataclass(frozen=True, slots=True, kw_only=True)
class ScheduledCard:
    card_id: UUID
    note_id: UUID
    deck_id: UUID
    version: int
    state: str
    due: datetime | None
    buried: bool
    interval_days: int
    reps: int
    lapses: int
    suspended: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Answer:
    card_id: UUID
    card_version: int
    rating: Rating
    client_review_id: UUID
    duration_ms: int
    deck_id: UUID | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ReviewResult:
    client_review_id: UUID
    card: ScheduledCard
    leech: bool
    buried_card_ids: Sequence[UUID]
    counts: DeckCounts


@dataclass(frozen=True, slots=True, kw_only=True)
class UndoResult:
    client_review_id: UUID
    rating: Rating
    card: ScheduledCard
    counts: DeckCounts


def _config(settings: DeckSettings) -> PresetConfig:
    options = settings.options
    parameters = settings.fsrs_params
    return PresetConfig(
        learning_steps=tuple(timedelta(seconds=step) for step in options["learning_steps"]),
        relearning_steps=tuple(timedelta(seconds=step) for step in options["relearning_steps"]),
        desired_retention=settings.desired_retention,
        fsrs_params=None if parameters is None else tuple(parameters),
        maximum_interval=options["maximum_interval"],
        enable_fuzz=options["enable_fuzz"],
    )


def _sched_state(card: CardRow) -> CardSchedState:
    return CardSchedState(
        fuzz_seed=card.id.int,
        state=CardState(card.state),
        step=card.step,
        stability=card.stability,
        difficulty=card.difficulty,
        ease_factor=card.ease_factor,
        interval_days=card.interval_days,
        reps=card.reps,
        lapses=card.lapses,
        last_review=card.last_review,
    )


def _queued(card: CardRow | Candidate, card_id: UUID) -> NewCard | StudiedCard:
    suspended, buried_until = (
        (card.suspended, card.buried_until) if isinstance(card, CardRow) else (False, None)
    )
    if card.state == CardState.NEW.value or card.due is None or card.last_review is None:
        return NewCard(
            card_id=card_id,
            deck_id=card.deck_id,
            new_position=card.new_position,
            suspended=suspended,
            buried_until=buried_until,
        )
    return StudiedCard(
        card_id=card_id,
        deck_id=card.deck_id,
        state=CardState(card.state),
        due=card.due,
        last_review=card.last_review,
        suspended=suspended,
        buried_until=buried_until,
    )


@dataclass(frozen=True, slots=True)
class _NoteTypeParts:
    css: str
    fields: Mapping[UUID, str]
    templates: Mapping[UUID, tuple[str, str]]


@dataclass(frozen=True, slots=True)
class _Loaded:
    card: CardRow
    note: NoteRow
    parts: _NoteTypeParts
    settings: DeckSettings


@dataclass(slots=True)
class _Batch:
    now: datetime
    cards: list[StudyCard] = field(default_factory=list)
    used: int = 0
    full: bool = False

    def render(self, loaded: Sequence[_Loaded]) -> None:
        for item in loaded:
            shown = _shown(item, self.now)
            size = len(shown.front) + len(shown.back) + len(shown.css)
            size += sum(len(sound.media_id) for sound in (*shown.audio_front, *shown.audio_back))
            if not fits_the_batch(used=self.used, cards=len(self.cards), size=size):
                self.full = True
                return
            self.cards.append(shown)
            self.used += size


def _shown(item: _Loaded, now: datetime) -> StudyCard:
    card, parts = item.card, item.parts
    front, back = parts.templates[card.template_id]
    values = {name: item.note.fields.get(str(key), "") for key, name in parts.fields.items()}
    rendered = NoteCards(CardTemplate.parse(front, back), NoteFields(values)).render(
        card.ord or None
    )
    preview = SCHEDULER.preview(_sched_state(card), now, _config(item.settings))
    seconds = {rating: int(interval.total_seconds()) for rating, interval in preview.items()}
    return StudyCard(
        card_id=card.id,
        note_id=card.note_id,
        deck_id=card.deck_id,
        version=card.version,
        state=CardState(card.state).name.lower(),
        due=card.due,
        buried=False,
        front=rendered.front,
        back=rendered.back,
        css=parts.css,
        audio_front=rendered.audio_front,
        audio_back=rendered.audio_back,
        autoplay_audio=item.settings.options["autoplay_audio"],
        intervals=Intervals(
            again=seconds[Rating.AGAIN],
            hard=seconds[Rating.HARD],
            good=seconds[Rating.GOOD],
            easy=seconds[Rating.EASY],
        ),
    )


async def _parts_of(note_types: NoteTypes, row: NoteTypeRow) -> _NoteTypeParts:
    fields = await note_types.fields_of([row.id])
    templates = await note_types.templates_of([row.id])
    return _NoteTypeParts(
        row.css,
        {item.id: item.name for item in fields},
        {item.id: (item.front, item.back) for item in templates},
    )


def _scheduled(card: CardRow, today: date) -> ScheduledCard:
    return ScheduledCard(
        card_id=card.id,
        note_id=card.note_id,
        deck_id=card.deck_id,
        version=card.version,
        state=CardState(card.state).name.lower(),
        due=card.due,
        interval_days=card.interval_days,
        reps=card.reps,
        lapses=card.lapses,
        suspended=card.suspended,
        buried=card.buried_until is not None and card.buried_until > today,
    )


def _iso(moment: datetime | None) -> str | None:
    return None if moment is None else moment.isoformat()


def _moment(text: str | None) -> datetime | None:
    return None if text is None else datetime.fromisoformat(text)


def _snapshot(card: CardRow) -> dict[str, object]:
    return {
        "state": card.state,
        "step": card.step,
        "stability": card.stability,
        "difficulty": card.difficulty,
        "ease_factor": card.ease_factor,
        "interval_days": card.interval_days,
        "reps": card.reps,
        "lapses": card.lapses,
        "due": _iso(card.due),
        "last_review": _iso(card.last_review),
    }


def _apply(card: CardRow, outcome: ReviewOutcome) -> None:
    after = outcome.state
    card.state = after.state.value
    card.step = after.step
    card.stability = after.stability
    card.difficulty = after.difficulty
    card.interval_days = after.interval_days
    card.reps = after.reps
    card.lapses = after.lapses
    card.last_review = after.last_review
    card.due = outcome.due
    card.version += 1


def _restore(card: CardRow, before: Mapping[str, object]) -> None:
    for name in RESTORED:
        setattr(card, name, before[name])
    card.due = _moment(before["due"])  # type: ignore[arg-type]
    card.last_review = _moment(before["last_review"])  # type: ignore[arg-type]
    card.version += 1


def _touch(note: NoteRow, tags: list[str]) -> None:
    note.tags = tags
    note.version += 1
    note.updated_at = func.clock_timestamp()


def _bury_siblings(
    cards: Mapping[UUID, CardRow], answered: UUID, settings: DeckSettings, day: LogicalDay
) -> list[dict[str, object]]:
    rules = BuryRules(
        new=settings.options["bury_new"],
        review=settings.options["bury_review"],
        interday=settings.options["bury_interday"],
    )
    until = day.date + ONE_DATE
    buried: list[dict[str, object]] = []
    for card_id, sibling in cards.items():
        if card_id == answered:
            continue
        if not is_buried_with_its_sibling(_queued(sibling, card_id), rules, day):
            continue
        was = None if sibling.buried_until is None else sibling.buried_until.isoformat()
        buried.append({"card_id": str(card_id), "was": was, "until": until.isoformat()})
        sibling.buried_until = until
        sibling.version += 1
    return buried


def _first_result(
    log: ReviewLogRow, note_id: UUID, *, is_buried: bool
) -> tuple[ScheduledCard, bool, list[UUID]]:
    answer: dict[str, Any] = log.snapshot_before["answer"]  # type: ignore[assignment]
    card = ScheduledCard(
        card_id=log.card_id,
        note_id=note_id,
        deck_id=UUID(answer["deck_id"]),
        version=answer["version"],
        state=answer["state"],
        due=_moment(answer["due"]),
        interval_days=answer["interval_days"],
        reps=answer["reps"],
        lapses=answer["lapses"],
        suspended=answer["suspended"],
        buried=is_buried,
    )
    return card, answer["leech"], [UUID(item["card_id"]) for item in answer["buried"]]


async def _record(
    study: Study, note_id: UUID, answer: Answer, now: datetime, day: LogicalDay
) -> tuple[ScheduledCard, bool, list[UUID], CardState]:
    note = await study.hold_note(note_id)
    cards = await study.hold_cards(note_id)
    card = cards.get(answer.card_id)
    if note is None or card is None:
        raise card_not_found()
    queued = _queued(card, card.id)
    if card.version != answer.card_version or queued.is_set_aside(day.date):
        raise _card_changed()
    settings = (await study.settings([card.deck_id]))[card.deck_id]
    before = _sched_state(card)
    snapshot = _snapshot(card)
    state_before = card.state
    outcome = SCHEDULER.review(before, answer.rating, now, _config(settings))
    _apply(card, outcome)
    leech = warns_of_leech(before.lapses, card.lapses, settings.options["leech_threshold"])
    tagged = leech and LEECH_TAG not in note.tags
    suspends = leech and settings.options["leech_action"] == SUSPEND
    if tagged:
        _touch(note, [*note.tags, LEECH_TAG])
    if suspends:
        card.suspended = True
    buried = _bury_siblings(cards, card.id, settings, day)
    result = {
        "deck_id": str(card.deck_id),
        "version": card.version,
        "state": CardState(card.state).name.lower(),
        "due": _iso(card.due),
        "interval_days": card.interval_days,
        "reps": card.reps,
        "lapses": card.lapses,
        "suspended": card.suspended,
        "leech": leech,
        "tagged": tagged,
        "suspended_by_leech": suspends,
        "buried": buried,
    }
    await study.add_log(
        {
            "card_id": card.id,
            "client_review_id": answer.client_review_id,
            "rating": answer.rating.value,
            "state_before": state_before,
            "snapshot_before": snapshot | {"answer": result},
            "reviewed_at": now,
            "duration_ms": answer.duration_ms,
        }
    )
    return (
        _scheduled(card, day.date),
        leech,
        [UUID(str(item["card_id"])) for item in buried],
        CardState(state_before),
    )


async def _hold_last_answer(
    study: Study, day: LogicalDay
) -> tuple[ReviewLogRow, NoteRow, dict[UUID, CardRow]]:
    found = await study.last_undoable(day.start, day.end)
    while found is not None:
        log, note_id = found
        note = await study.hold_note(note_id)
        cards = await study.hold_cards(note_id)
        found = await study.last_undoable(day.start, day.end)
        if note is not None and found is not None and found[0].id == log.id:
            return log, note, cards
    raise _nothing_to_undo()


@dataclass(frozen=True, slots=True)
class StudyService:
    sessions: async_sessionmaker[AsyncSession]
    clock: Clock

    async def next_cards(
        self, user_id: UUID, deck_id: UUID, limit: int, study: StudyClock
    ) -> StudyBatch:
        now = self.clock()
        async with self.sessions() as session:
            decks = Decks(session, user_id)
            today = await today_of(decks, study, now)
            if deck_id not in today.tree.decks():
                raise deck_not_found()
            repository = Study(session, user_id)
            settings = await repository.settings(list(today.tree.subtree(deck_id)))
            if deck_id not in settings:
                raise deck_not_found()
            candidates = await _candidates(repository, today, list(settings))
        latest = {item.card_id: item for item in candidates}
        mix = NewReviewMix(settings[deck_id].options["new_review_mix"])
        queue = await asyncio.to_thread(
            build_queue,
            (_queued(item, item.card_id) for item in latest.values()),
            tree=today.tree,
            deck_id=deck_id,
            now=now,
            day=today.day,
            new_review_mix=mix,
        )
        counts = DeckCounts(
            new=len(queue.new), learning=queue.learning_count, review=len(queue.due)
        )
        chosen = {card.card_id: latest[card.card_id].version for card in queue.cards[:limit]}
        return StudyBatch(
            await self._render(user_id, chosen, settings, now, today.day.date), counts
        )

    async def _render(
        self,
        user_id: UUID,
        selected: Mapping[UUID, int],
        settings: Mapping[UUID, DeckSettings],
        now: datetime,
        today: date,
    ) -> list[StudyCard]:
        batch = _Batch(now)
        for chunk in batched(selected, RENDERED_AT_ONCE, strict=False):
            async with self.sessions() as session:
                rows = await Study(session, user_id).cards_to_show(chunk)
                note_types = NoteTypes(session, user_id)
                versions = {row.id: row.version for _, _, row in rows}
                known: dict[UUID, _NoteTypeParts] = {}
                for type_id, version in sorted(versions.items()):
                    current = await note_types.get(type_id, share=True)
                    if current is not None and current.version == version:
                        known[type_id] = await _parts_of(note_types, current)
            found = {card.id: (card, note, row.id) for card, note, row in rows}
            loaded = [
                _Loaded(card, note, known[type_id], settings[card.deck_id])
                for card, note, type_id in (found[key] for key in chunk if key in found)
                if card.version == selected[card.id]
                and type_id in known
                and card.deck_id in settings
                and card.template_id in known[type_id].templates
                and not _queued(card, card.id).is_set_aside(today)
            ]
            await asyncio.to_thread(batch.render, loaded)
            if batch.full:
                break
        return batch.cards

    async def review(self, user_id: UUID, answer: Answer, study: StudyClock) -> ReviewResult:
        with refusing({}):
            async with self.sessions.begin() as session:
                await lock_owner(session, user_id)
                await _check_deck(session, user_id, answer.deck_id)
                repository = Study(session, user_id)
                first = await repository.answer_of(answer.client_review_id)
                if first is not None:
                    log, note_id, until, current_deck = first
                    if (log.card_id, log.rating) != (answer.card_id, answer.rating.value):
                        raise _review_id_reused()
                    card, leech, buried = _first_result(
                        log,
                        note_id,
                        is_buried=until is not None and until > study.day(self.clock()).date,
                    )
                else:
                    note_of_card = await repository.note_of(answer.card_id)
                    if note_of_card is None:
                        raise card_not_found()
                    now = self.clock()
                    day = study.day(now)
                    card, leech, buried, previous = await _record(
                        repository, note_of_card, answer, now, day
                    )
                    current_deck = card.deck_id
        if first is None:
            logger.info(
                "review.recorded",
                rating=answer.rating.value,
                state_from=previous.name.lower(),
                state_to=card.state,
                interval_days=card.interval_days,
            )
        counts = await self._counts(user_id, answer.deck_id or current_deck, study)
        return ReviewResult(
            client_review_id=answer.client_review_id,
            card=card,
            leech=leech,
            buried_card_ids=buried,
            counts=counts,
        )

    async def undo(self, user_id: UUID, deck_id: UUID | None, study: StudyClock) -> UndoResult:
        with refusing({}):
            async with self.sessions.begin() as session:
                await lock_owner(session, user_id)
                await _check_deck(session, user_id, deck_id)
                repository = Study(session, user_id)
                now = self.clock()
                day = study.day(now)
                log, note, cards = await _hold_last_answer(repository, day)
                card = cards[log.card_id]
                _undo(log, note, cards, card, now)
                rating, client_review_id = Rating(log.rating), log.client_review_id
                undone = _scheduled(card, day.date)
        logger.info("review.undone", rating=rating.value)
        counts = await self._counts(user_id, deck_id or undone.deck_id, study)
        return UndoResult(
            client_review_id=client_review_id, rating=rating, card=undone, counts=counts
        )

    async def _counts(self, user_id: UUID, deck_id: UUID, study: StudyClock) -> DeckCounts:
        async with self.sessions() as session:
            decks = Decks(session, user_id)
            today = await today_of(decks, study, self.clock())
            if deck_id not in today.tree.decks():
                return DeckCounts(new=0, learning=0, review=0)
            return await counts_of(decks, today, deck_id)


def _undo(
    log: ReviewLogRow,
    note: NoteRow,
    cards: Mapping[UUID, CardRow],
    card: CardRow,
    now: datetime,
) -> None:
    answer: dict[str, Any] = log.snapshot_before["answer"]  # type: ignore[assignment]
    _restore(card, log.snapshot_before)
    if answer["suspended_by_leech"]:
        card.suspended = False
    if answer["tagged"] and LEECH_TAG in note.tags:
        _touch(note, [tag for tag in note.tags if tag != LEECH_TAG])
    for item in answer["buried"]:
        sibling = cards.get(UUID(item["card_id"]))
        if sibling is None or sibling.buried_until != date.fromisoformat(item["until"]):
            continue
        sibling.buried_until = None if item["was"] is None else date.fromisoformat(item["was"])
        sibling.version += 1
    log.undone_at = now


async def _check_deck(session: AsyncSession, user_id: UUID, deck_id: UUID | None) -> None:
    if deck_id is not None and await Decks(session, user_id).get(deck_id) is None:
        raise deck_not_found()


async def _candidates(repository: Study, today: Today, deck_ids: Sequence[UUID]) -> list[Candidate]:
    window = today.window
    allowances = {deck_id: today.tree.allowance(deck_id) for deck_id in deck_ids}
    return [
        *await repository.learning(deck_ids, window),
        *await repository.due({key: item.reviews for key, item in allowances.items()}, window),
        *await repository.new({key: item.new for key, item in allowances.items()}, window),
    ]
