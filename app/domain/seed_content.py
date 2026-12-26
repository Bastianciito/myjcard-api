from collections.abc import Mapping
from dataclasses import dataclass

SEED_USERNAME = "dev@localhost"
SEED_TIMEZONE = "UTC"
SEED_DECK_PATH = ("Ejemplo", "Japonés")


@dataclass(frozen=True, slots=True)
class SeedNote:
    note_type: str
    fields: Mapping[str, str]
    tags: tuple[str, ...] = ("ejemplo",)


SEED_NOTES = (
    SeedNote("Básica", {"Anverso": "{猫|ねこ}", "Reverso": "gato"}),
    SeedNote("Básica + inversa", {"Anverso": "{犬|いぬ}", "Reverso": "perro"}),
    SeedNote(
        "Básica + inversa opcional",
        {"Anverso": "{水|みず}", "Reverso": "agua", "Inversa": ""},
    ),
    SeedNote("Cloze", {"Texto": "{{c1::東京}}は{{c2::日本}}の首都です。", "Extra": "Tokio"}),
)
