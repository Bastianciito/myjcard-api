import pytest
from app.domain.scheduling import PresetConfig
from app.domain.starting_content import (
    STARTING_ALGORITHM,
    STARTING_NOTE_TYPES,
    STARTING_OPTIONS,
    STARTING_RETENTION,
    NoteKind,
    StartingNoteType,
)
from app.domain.templates import CardTemplate, NoteCards, NoteFields, is_valid_field_name

WORDS = ("uno", "dos", "tres")
BY_NAME = {note_type.name: note_type for note_type in STARTING_NOTE_TYPES}


def shown_cards(note_type: StartingNoteType, values: dict[str, str]) -> list[tuple[str, str]]:
    fields = NoteFields(dict.fromkeys(note_type.fields, "") | values)
    shown = []
    for template in note_type.templates:
        cards = NoteCards(CardTemplate.parse(template.front, template.back), fields)
        numbers = cards.cloze_numbers() if note_type.kind is NoteKind.CLOZE else (None,)
        shown += [cards.render(number) for number in numbers]
    return [(card.front, card.back) for card in shown if card.exists]


def test_ac_wp101_the_note_types_have_the_names_and_fields_of_the_spec() -> None:
    assert {name: note_type.fields for name, note_type in BY_NAME.items()} == {
        "Básica": ("Anverso", "Reverso"),
        "Básica + inversa": ("Anverso", "Reverso"),
        "Básica + inversa opcional": ("Anverso", "Reverso", "Inversa"),
        "Cloze": ("Texto", "Extra"),
        "Escucha": ("Audio", "Transcripción", "Significado"),
    }
    assert [name for name, kind in BY_NAME.items() if kind.kind is NoteKind.CLOZE] == ["Cloze"]
    assert all(
        is_valid_field_name(name) for note_type in STARTING_NOTE_TYPES for name in note_type.fields
    )


@pytest.mark.parametrize(
    ("name", "values", "cards"),
    [
        ("Básica", {"Anverso": "uno", "Reverso": "dos"}, 1),
        ("Básica + inversa", {"Anverso": "uno", "Reverso": "dos"}, 2),
        ("Básica + inversa opcional", {"Anverso": "uno", "Reverso": "dos"}, 1),
        (
            "Básica + inversa opcional",
            {"Anverso": "uno", "Reverso": "dos", "Inversa": "tres"},
            2,
        ),
        ("Cloze", {"Texto": "{{c1::uno}} y {{c2::dos}}", "Extra": "tres"}, 2),
        ("Escucha", {"Audio": "uno", "Transcripción": "dos", "Significado": "tres"}, 1),
    ],
)
def test_ac_wp101_each_note_type_makes_its_cards_and_their_backs_show_all_but_inversa(
    name: str, values: dict[str, str], cards: int
) -> None:
    shown = shown_cards(BY_NAME[name], values)

    assert len(shown) == cards
    texts = "".join(text for field, text in values.items() if field != "Inversa")
    for _, back in shown:
        assert [word in back for word in WORDS] == [word in texts for word in WORDS]


def test_ac_wp101_the_reverse_card_asks_for_the_back() -> None:
    fronts = [
        front
        for front, _ in shown_cards(
            BY_NAME["Básica + inversa opcional"],
            {"Anverso": "uno", "Reverso": "dos", "Inversa": "tres"},
        )
    ]

    assert ["uno" in front for front in fronts] == [True, False]
    assert ["dos" in front for front in fronts] == [False, True]


def test_ac_wp101_the_default_preset_has_the_values_of_the_spec() -> None:
    scheduling = PresetConfig()
    seconds = [step.total_seconds() for step in scheduling.learning_steps]

    assert ("fsrs", scheduling.desired_retention) == (STARTING_ALGORITHM, STARTING_RETENTION)
    assert dict(STARTING_OPTIONS) == {
        "new_per_day": 20,
        "reviews_per_day": 200,
        "learning_steps": seconds,
        "relearning_steps": [600],
        "maximum_interval": scheduling.maximum_interval,
        "enable_fuzz": True,
        "bury_new": False,
        "bury_review": False,
        "bury_interday": False,
        "leech_threshold": 8,
        "leech_action": "tag_only",
        "autoplay_audio": True,
        "new_order": "sequential",
        "new_review_mix": "mix",
    }
