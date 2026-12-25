from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

STARTING_PRESET_NAME = "Predeterminado"
STARTING_ALGORITHM = "fsrs"
STARTING_RETENTION = 0.90
STARTING_OPTIONS: Mapping[str, object] = MappingProxyType(
    {
        "new_per_day": 20,
        "reviews_per_day": 200,
        "learning_steps": [60, 600],
        "relearning_steps": [600],
        "maximum_interval": 36_500,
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
)


class NoteKind(StrEnum):
    STANDARD = "standard"
    CLOZE = "cloze"


@dataclass(frozen=True, slots=True)
class StartingTemplate:
    name: str
    front: str
    back: str


@dataclass(frozen=True, slots=True)
class StartingNoteType:
    name: str
    fields: tuple[str, ...]
    templates: tuple[StartingTemplate, ...]
    kind: NoteKind = NoteKind.STANDARD


STARTING_NOTE_TYPES = (
    StartingNoteType(
        "Básica",
        ("Anverso", "Reverso"),
        (StartingTemplate("Carta 1", "{{Anverso}}", "{{FrontSide}}\n\n{{Reverso}}"),),
    ),
    StartingNoteType(
        "Básica + inversa",
        ("Anverso", "Reverso"),
        (
            StartingTemplate("Carta 1", "{{Anverso}}", "{{FrontSide}}\n\n{{Reverso}}"),
            StartingTemplate("Carta 2", "{{Reverso}}", "{{FrontSide}}\n\n{{Anverso}}"),
        ),
    ),
    StartingNoteType(
        "Básica + inversa opcional",
        ("Anverso", "Reverso", "Inversa"),
        (
            StartingTemplate(
                "Carta 1", "{{Anverso}}", "{{FrontSide}}\n\n{{Reverso}}\n\n{{Inversa}}"
            ),
            StartingTemplate(
                "Carta 2",
                "{{#Inversa}}{{Reverso}}{{/Inversa}}",
                "{{FrontSide}}\n\n{{Anverso}}\n\n{{Inversa}}",
            ),
        ),
    ),
    StartingNoteType(
        "Cloze",
        ("Texto", "Extra"),
        (StartingTemplate("Carta 1", "{{cloze:Texto}}", "{{cloze:Texto}}\n\n{{Extra}}"),),
        kind=NoteKind.CLOZE,
    ),
    StartingNoteType(
        "Escucha",
        ("Audio", "Transcripción", "Significado"),
        (
            StartingTemplate(
                "Carta 1",
                "{{Audio}}",
                "{{FrontSide}}\n\n{{Transcripción}}\n\n{{Significado}}",
            ),
        ),
    ),
)
